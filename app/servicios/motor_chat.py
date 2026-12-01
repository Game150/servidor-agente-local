"""Gestión del proceso llama-server que ejecuta el modelo.

El API inicia su propio llama-server la primera vez que se necesita y lo reinicia
cuando cambia el modelo o sus opciones. Nunca detiene procesos ajenos: si el puerto
ya está ocupado informa el error y no toca a quien lo usa.

Hay una única instancia compartida, `motor`. Solicitudes del mismo agente
pueden ejecutarse concurrentemente; los cambios de configuración esperan a
que terminen las respuestas activas.
"""
import asyncio
import glob
import os
import socket
from pathlib import Path

import httpx

from app.nucleo.registro import logger
from app.servicios.configuracion_chat import Agente, ConfiguracionChat
from app.servicios.coordinador import Coordinador
from app.servicios.logs_motor import encabezado_arranque, volcar_salida


class ErrorMotor(Exception):
    """No se pudo iniciar o usar llama-server; `estado` es el código HTTP sugerido."""

    def __init__(self, mensaje: str, estado: int = 503):
        super().__init__(mensaje)
        self.estado = estado


class MotorChat:
    """Un proceso propio para llama-server y su cliente HTTP compartido."""

    def __init__(self):
        self._proceso = None      # asyncio.subprocess.Process de llama-server
        self._huella = None       # configuración con la que se inició; si cambia, se reinicia
        self._cliente = None      # cliente HTTP compartido para hablar con llama-server
        self._lector = None       # tarea que vuelca la salida del proceso al log
        self._agente_id = None
        self._modelo = None
        self._listo = False       # True cuando /health respondió 200
        self._coordinador = Coordinador(self)

    @staticmethod
    def huella(config: ConfiguracionChat, agente: Agente):
        """Identifica todas las opciones que requieren reiniciar llama-server."""
        return (
            config.ejecutable, config.puerto, agente.modelo, agente.motor,
            config.rocm_runtime_dir,
        )

    def es_compatible(self, config: ConfiguracionChat, agente: Agente) -> bool:
        """Indica si el proceso activo sirve la configuración solicitada."""
        return (
            self._proceso is not None
            and self._proceso.returncode is None
            and self._huella == self.huella(config, agente)
        )

    async def reservar(self, config: ConfiguracionChat, agente: Agente):
        """Prepara el modelo y reserva capacidad hasta que se invoque `liberar()`."""
        await self._coordinador.reservar(config, agente)

    async def liberar(self):
        """Libera la capacidad reservada por una solicitud."""
        await self._coordinador.liberar()

    def estado(self) -> dict:
        """Resumen del proceso propio; no consulta a llama-server."""
        activo = self._proceso is not None and self._proceso.returncode is None
        return {
            "activo": activo,
            "listo": activo and self._listo,
            "agente": self._agente_id if activo else None,
            "modelo": self._modelo if activo else None,
            "pid": self._proceso.pid if activo else None,
        }

    async def detener(self) -> bool:
        """Espera a que terminen las respuestas en curso y detiene el proceso propio.

        Devuelve True si había un proceso activo. Las solicitudes nuevas esperan
        detrás de esta y, después, pueden volver a iniciar el motor.
        """
        return await self._coordinador.detener()

    async def preparar(self, config: ConfiguracionChat, agente: Agente):
        """Deja llama-server listo para `agente`; debe llamarse con el motor reservado.

        Si ya corre con la misma configuración no hace nada. Si no, detiene el proceso
        anterior, lanza uno nuevo y espera a que el modelo termine de cargar.
        """
        # Si cualquiera de estos datos cambia hace falta reiniciar el proceso.
        huella = self.huella(config, agente)
        if self._proceso is not None and self._proceso.returncode is None and self._huella == huella:
            return
        if not config.ejecutable.is_file():
            raise ErrorMotor(f"No existe el ejecutable llama-server: {config.ejecutable}")
        modelo = await asyncio.to_thread(self._resolver_modelo, agente.modelo)

        await self._detener()
        if await asyncio.to_thread(self._puerto_ocupado, config.puerto):
            raise ErrorMotor(f"El puerto {config.puerto} ya está ocupado; no se modificó ese proceso.")

        logger.info("Iniciando llama-server para agente=%s.", agente.id)
        entorno = os.environ.copy()
        if config.rocm_runtime_dir is not None:
            # El runtime ROCm se antepone al PATH solo de este proceso, no del sistema.
            entorno["PATH"] = os.pathsep.join(
                parte for parte in (str(config.rocm_runtime_dir), entorno.get("PATH", "")) if parte
            )
        argumentos = [
            str(config.ejecutable), "-m", str(modelo),
            "--host", "127.0.0.1", "--port", str(config.puerto),
            *agente.motor.argumentos,
        ]
        try:
            # La salida se captura para guardarla en un archivo y resumirla en la consola.
            # `limit` amplía el máximo de una línea para que una larga no corte la lectura.
            self._proceso = await asyncio.create_subprocess_exec(
                *argumentos,
                cwd=str(config.ejecutable.parent), stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
                limit=1024 * 1024, env=entorno,
            )
        except OSError as error:
            raise ErrorMotor(f"No se pudo iniciar llama-server: {error}") from error
        self._huella = huella
        self._agente_id = agente.id
        self._modelo = modelo.name
        self._listo = False
        flujo = self._proceso.stdout
        if flujo is not None:
            ruta_log = None if config.directorio_logs is None else config.directorio_logs / "llama-server.log"
            self._lector = asyncio.create_task(volcar_salida(
                flujo, ruta_log, encabezado_arranque(agente.id, argumentos), config.log_max_bytes,
            ))
        if self._cliente is None:
            self._cliente = httpx.AsyncClient(timeout=httpx.Timeout(30.0, read=None), trust_env=False)
        try:
            await self._esperar_listo(config)
            self._listo = True
        except BaseException:
            # También se detiene el proceso si se cancela durante la carga.
            await self._detener()
            raise

    @staticmethod
    def _resolver_modelo(modelo: Path) -> Path:
        """Devuelve el archivo del modelo; si no está en la ruta exacta, lo busca en su carpeta.

        La búsqueda recursiva permite indicar solo el nombre del GGUF cuando los
        modelos están repartidos en subcarpetas. Si hay más de uno con ese nombre se
        rechaza para no cargar el equivocado.
        """
        if modelo.is_file():
            return modelo
        if not modelo.parent.is_dir():
            raise ErrorMotor(f"No existe el directorio del modelo: {modelo.parent}")
        try:
            encontrados = [ruta for ruta in modelo.parent.rglob(glob.escape(modelo.name)) if ruta.is_file()]
        except OSError as fallo:
            raise ErrorMotor(f"No se pudo buscar el modelo {modelo.name}: {fallo}") from fallo
        if not encontrados:
            raise ErrorMotor(f"No existe el modelo del agente: {modelo}")
        if len(encontrados) > 1:
            raise ErrorMotor(f"Hay varios modelos llamados {modelo.name}; indicá una ruta relativa.")
        return encontrados[0]

    @staticmethod
    def _puerto_ocupado(puerto):
        """True si algo ya escucha en ese puerto local (se intenta conectar)."""
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as conexion:
            conexion.settimeout(0.5)
            return conexion.connect_ex(("127.0.0.1", puerto)) == 0

    async def _esperar_listo(self, config):
        """Consulta /health cada 0,5 s hasta que el modelo termine de cargar.

        llama-server responde 503 mientras carga; falla si el proceso muere o si
        se supera `espera_inicio`.
        """
        limite = asyncio.get_running_loop().time() + config.espera_inicio
        while asyncio.get_running_loop().time() < limite:
            if self._proceso.returncode is not None:
                raise ErrorMotor(f"llama-server terminó al iniciar (código {self._proceso.returncode}).")
            try:
                respuesta = await self._cliente.get(
                    f"http://127.0.0.1:{config.puerto}/health", timeout=2.0,
                )
                if respuesta.status_code == 200 and self._proceso.returncode is None:
                    return
            except httpx.RequestError:
                pass  # todavía no acepta conexiones
            await asyncio.sleep(0.5)
        raise ErrorMotor("llama-server no terminó de cargar dentro del tiempo configurado.")

    async def enviar(self, config, payload, endpoint="chat/completions"):
        """Envía una inferencia a llama-server y devuelve la respuesta sin leer."""
        # El timeout de lectura mide la inactividad entre datos, no la duración total.
        peticion = self._cliente.build_request(
            "POST", f"http://127.0.0.1:{config.puerto}/v1/{endpoint}", json=payload,
            timeout=httpx.Timeout(30.0, read=config.timeout_inactividad),
        )
        return await self._cliente.send(peticion, stream=True)

    async def tokenizar(self, config: ConfiguracionChat, contenido: str) -> int:
        """Cuenta tokens con el mismo tokenizer que usa llama-server."""
        try:
            respuesta = await self._cliente.post(
                f"http://127.0.0.1:{config.puerto}/tokenize",
                json={"content": contenido, "add_special": True},
                timeout=30,
            )
            respuesta.raise_for_status()
            tokens = respuesta.json().get("tokens")
        except (httpx.HTTPError, ValueError, AttributeError) as fallo:
            raise ErrorMotor("No se pudo medir el contexto para compactar.", 503) from fallo
        if not isinstance(tokens, list) or not all(type(token) is int for token in tokens):
            raise ErrorMotor("llama-server devolvió un conteo de tokens inválido.", 502)
        return len(tokens)

    async def _detener(self):
        """Termina el proceso (pide cerrar; si no responde en 15 s, lo mata) y limpia el estado."""
        proceso, self._proceso = self._proceso, None
        lector, self._lector = self._lector, None
        self._huella = None
        self._agente_id = None
        self._modelo = None
        self._listo = False
        try:
            if proceso is None or proceso.returncode is not None:
                return
            try:
                proceso.terminate()
            except ProcessLookupError:
                await proceso.wait()
                return
            try:
                await asyncio.wait_for(proceso.wait(), timeout=15)
            except asyncio.TimeoutError:
                proceso.kill()
                await proceso.wait()
        finally:
            await self._esperar_lector(lector)

    @staticmethod
    async def _esperar_lector(lector):
        """Deja que el lector termine de volcar las últimas líneas del proceso detenido."""
        if lector is None:
            return
        try:
            await asyncio.wait_for(lector, timeout=5)
        except asyncio.TimeoutError:
            pass  # wait_for ya canceló la tarea
        except Exception:
            logger.exception("Falló el registro de la salida de llama-server.")

    async def cerrar(self):
        """Apagado del servidor: detiene llama-server y cierra el cliente HTTP."""
        try:
            await self.detener()
        finally:
            if self._cliente is not None:
                await self._cliente.aclose()
                self._cliente = None


# Instancia única compartida por todo el API.
motor = MotorChat()
