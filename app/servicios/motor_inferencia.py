import json
import logging
import os
import re
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

from app.nucleo.config import (
    BASE_DIR,
    LLAMA_HOST,
    LLAMA_PORT,
    LLAMA_ROCM_RUNTIME_DIR,
    LLAMA_URL,
    LOG_DIR,
    LOG_MAX_BYTES,
    STARTUP_TIMEOUT,
    resolver_llama_server,
)
from app.servicios.registro_modelos import buscar_modelo

logger = logging.getLogger("uvicorn.error")

# Opener sin proxy: nunca hay que pasar por un proxy para hablar con localhost.
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def resumen_llama_linea(linea: str) -> str | None:
    """Convierte eventos técnicos seleccionados en mensajes legibles."""
    texto = linea.rstrip()
    if not texto:
        return None
    if "print_timing:" in texto:
        metrica = re.search(
            r"(prompt eval time|eval time) =\s+[\d.]+ ms /\s+(\d+) tokens"
            r"(?:\s+\([\s\d.]+ ms per token,\s+([\d.]+) tokens per second\))?",
            texto,
        )
        if metrica:
            tipo, tokens, velocidad = metrica.groups()
            etiqueta = "Lectura del contexto" if tipo == "prompt eval time" else "Generación"
            ritmo = f"{velocidad} tokens/s" if velocidad else "velocidad no informada"
            return f"{etiqueta}: {ritmo} ({tokens} tokens)"
        return None
    if "model loaded" in texto:
        return "Modelo preparado."
    if "listening on " in texto:
        direccion = texto.split("listening on ", 1)[1].strip()
        return f"Motor disponible en {direccion}."
    if "load_model: initializing" in texto:
        coincidencia = re.search(r"n_ctx_slot = (\d+)", texto)
        return (
            f"Contexto preparado: {coincidencia.group(1)} tokens."
            if coincidencia else "Contexto preparado."
        )
    if "llama threadpool init" in texto:
        coincidencia = re.search(r"n_threads = (\d+)", texto)
        return (
            f"CPU: usando {coincidencia.group(1)} hilos."
            if coincidencia else "CPU preparada."
        )
    if "failed to fit params" in texto:
        return (
            "No hay memoria suficiente para descargar todo en GPU; "
            "parte del modelo puede quedar en CPU."
        )
    if "Template supports tool calls but does not natively describe tools" in texto:
        return "La plantilla admite herramientas, pero puede no describirlas correctamente."
    if "The UI is disabled" in texto:
        return "Interfaz web desactivada."
    if re.search(r"\sE\s", texto):
        detalle = re.sub(r"^.*?\sE\s+\S+\s+", "", texto).strip()
        return f"Error del motor: {detalle or texto}"
    return None


def huella_de(agente: dict) -> str:
    """Identifica con qué modelo y qué configuración corre llama-server.

    Si dos agentes comparten huella pueden compartir el mismo proceso; si
    cambia (otro modelo o, por ejemplo, otro ctx_size) hay que reiniciarlo.
    """
    return json.dumps([agente["modelo"], agente["motor"]], sort_keys=True)


def construir_argumentos(
    binario: Path,
    ruta_modelo: Path,
    motor: dict,
    host: str = LLAMA_HOST,
    port: int = LLAMA_PORT,
    embedding: bool = False,
) -> list[str]:
    argumentos = [
        str(binario),
        "-m", str(ruta_modelo),
        "-ngl", str(motor["gpu_layers"]),
        # Ojo: llama-server reparte el contexto entre los slots paralelos
        # (contexto por slot = ctx_size / parallel).
        "-c", str(motor["ctx_size"]),
        "-np", str(motor["parallel"]),
        "-ctk", motor["cache_type_k"],
        "-ctv", motor["cache_type_v"],
        "--host", host,
        "--port", str(port),
    ]

    if embedding:
        argumentos.append("--embedding")

    if motor.get("batch_size") is not None:
        argumentos += ["--batch-size", str(motor["batch_size"])]

    if motor.get("ubatch_size") is not None:
        argumentos += ["--ubatch-size", str(motor["ubatch_size"])]

    if motor.get("flash_attn"):
        argumentos += ["-fa", motor["flash_attn"]]

    if motor.get("threads"):
        argumentos += ["-t", str(motor["threads"])]

    if motor.get("threads_batch"):
        argumentos += ["-tb", str(motor["threads_batch"])]

    extra_args = list(motor.get("extra_args", []))

    if motor.get("ngram_mod"):
        def extra_args_define(opcion: str) -> bool:
            return any(
                argumento == opcion or argumento.startswith(f"{opcion}=")
                for argumento in extra_args
            )

        if extra_args_define("--spec-type"):
            indice_tipo = next(
                indice
                for indice, argumento in enumerate(extra_args)
                if argumento == "--spec-type"
                or argumento.startswith("--spec-type=")
            )
            tipo = extra_args[indice_tipo].partition("=")[2]
            if not tipo and indice_tipo + 1 < len(extra_args):
                tipo = extra_args[indice_tipo + 1]
            if "ngram-mod" not in tipo.split(","):
                raise ValueError(
                    "motor.ngram_mod requiere que motor.extra_args no "
                    "sobrescriba --spec-type sin incluir ngram-mod"
                )
        else:
            argumentos += ["--spec-type", "ngram-mod"]

        opciones_ngram = (
            ("ngram_mod_n_match", "--spec-ngram-mod-n-match"),
            ("ngram_mod_n_min", "--spec-ngram-mod-n-min"),
            ("ngram_mod_n_max", "--spec-ngram-mod-n-max"),
        )
        for campo, opcion in opciones_ngram:
            if motor.get(campo) is not None and not extra_args_define(opcion):
                argumentos += [opcion, str(motor[campo])]

    for indice, argumento in enumerate(extra_args[:-1]):
        if argumento in ("--mmproj", "--slot-save-path"):
            ruta = Path(extra_args[indice + 1])
            if not ruta.is_absolute():
                extra_args[indice + 1] = str(BASE_DIR / ruta)
    argumentos += extra_args

    return argumentos


def verificar_soporte_ngram_mod(binario: Path) -> None:
    """Falla con un error explícito si el binario no expone las opciones."""
    try:
        resultado = subprocess.run(
            [str(binario), "--help"],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
    except subprocess.TimeoutExpired as error:
        raise RuntimeError(
            f"No se pudo verificar la compatibilidad ngram-mod de {binario}: "
            "llama-server no respondió a --help en 15 segundos."
        ) from error

    ayuda = resultado.stdout + resultado.stderr
    faltantes = [
        opcion
        for opcion in (
            "--spec-type",
            "--spec-ngram-mod-n-match",
            "--spec-ngram-mod-n-min",
            "--spec-ngram-mod-n-max",
        )
        if opcion not in ayuda
    ]
    tipos = next(
        (linea for linea in ayuda.splitlines() if "--spec-type" in linea),
        "",
    )
    if "ngram-mod" not in tipos:
        faltantes.append("--spec-type con ngram-mod")

    if resultado.returncode != 0 or faltantes:
        detalle = ", ".join(faltantes) if faltantes else "opciones no verificables"
        raise RuntimeError(
            "motor.ngram_mod está habilitado, pero el llama-server "
            f"'{binario}' no confirma compatibilidad con ngram-mod "
            f"(build y opciones requeridas: {detalle}). Actualiza llama.cpp."
        )


def _opciones_proceso() -> dict:
    if os.name == "nt":
        return {"creationflags": subprocess.CREATE_NO_WINDOW}

    return {"start_new_session": True}


def _entorno_proceso() -> dict[str, str]:
    entorno = os.environ.copy()
    if LLAMA_ROCM_RUNTIME_DIR:
        ruta_actual = entorno.get("PATH", "")
        entorno["PATH"] = os.pathsep.join(
            parte for parte in (LLAMA_ROCM_RUNTIME_DIR, ruta_actual) if parte
        )
    return entorno


def _puerto_ocupado(host: str = LLAMA_HOST, port: int = LLAMA_PORT) -> bool:
    try:
        with socket.create_connection((host, port), timeout=0.5):
            return True
    except OSError:
        return False


def _health_ok(url: str = LLAMA_URL) -> bool:
    try:
        with _OPENER.open(f"{url}/health", timeout=2) as respuesta:
            return respuesta.status == 200
    except (urllib.error.URLError, OSError, ValueError):
        # Incluye el 503 que llama-server devuelve mientras carga el modelo.
        return False


class MotorInferencia:
    """Controla un único proceso llama-server.

    Hay dos candados con funciones distintas:
      - `_op` serializa arranques (que pueden tardar minutos).
      - `_mu` protege el estado y solo se toma por instantes, así que
        consultar el estado nunca se bloquea mientras carga un modelo.
    """

    def __init__(
        self,
        host: str = LLAMA_HOST,
        port: int = LLAMA_PORT,
        embedding: bool = False,
        log_name: str = "llama-server.log",
    ) -> None:
        self._op = threading.Lock()
        self._mu = threading.Lock()
        self._host = host
        self._port = port
        self.url = f"http://{host}:{port}"
        self._embedding = embedding
        self._log_name = log_name
        self._proceso: subprocess.Popen | None = None
        self._modelo: str | None = None
        self._huella: str | None = None
        self._listo = False
        self._lector_log: threading.Thread | None = None

    # -- Estado -------------------------------------------------------------

    def _refrescar(self) -> None:
        """Descarta el proceso si murió. Requiere tener `_mu`."""
        if self._proceso is not None and self._proceso.poll() is not None:
            self._proceso = None
            self._modelo = None
            self._huella = None
            self._listo = False

    def estado(self) -> dict:
        with self._mu:
            self._refrescar()

            if self._proceso is None:
                nombre = "detenido"
            else:
                nombre = "listo" if self._listo else "iniciando"

            return {
                "ejecutandose": self._proceso is not None,
                "estado": nombre,
                "modelo_activo": self._modelo,
                "puerto": self._port,
            }

    def es_compatible(self, agente: dict) -> bool:
        """True si ya hay un llama-server listo con la configuración del agente."""
        huella = huella_de(agente)

        with self._mu:
            self._refrescar()

            return (
                self._proceso is not None
                and self._listo
                and self._huella == huella
            )

    # -- Arranque -----------------------------------------------------------

    def asegurar(self, agente: dict) -> dict:
        """Deja corriendo llama-server con la configuración del agente.

        Si ya está así no hace nada; si hay otro modelo (o la misma pero con
        otra configuración) lo reinicia. Bloquea hasta que el modelo termina
        de cargar, por lo que debe llamarse fuera del bucle de eventos.
        """
        with self._op:
            if self.es_compatible(agente):
                return {
                    "mensaje": "El modelo ya está ejecutándose.",
                    **self.estado(),
                }

            self._detener_proceso()
            inicio = time.monotonic()
            logger.info(
                "Iniciando %s para el agente %s (contexto: %s tokens)...",
                agente["modelo"],
                agente["id"],
                agente["motor"].get("ctx_size"),
            )
            self._lanzar(agente)
            self._esperar_listo()
            logger.info(
                "%s listo para el agente %s en %.1f s.",
                agente["modelo"],
                agente["id"],
                time.monotonic() - inicio,
            )

            return {
                "mensaje": "Motor de inferencia iniciado.",
                **self.estado(),
            }

    def _lanzar(self, agente: dict) -> None:
        binario = resolver_llama_server()

        if binario is None:
            raise FileNotFoundError(
                "No se encuentra llama-server. Definí LLAMA_SERVER_PATH en "
                "el .env o extraé llama.cpp en una carpeta 'llama*' dentro "
                "del proyecto."
            )

        logger.info("Motor de IA: %s.", binario.parent.name)

        modelo = buscar_modelo(agente["modelo"])

        if modelo is None:
            raise FileNotFoundError(
                f"No se encuentra el modelo '{agente['modelo']}' en el "
                "directorio de modelos."
            )

        if agente["motor"].get("ngram_mod"):
            verificar_soporte_ngram_mod(binario)

        if _puerto_ocupado(self._host, self._port):
            raise RuntimeError(
                f"El puerto {self._port} ya está en uso. ¿Quedó un "
                "llama-server anterior abierto? Revisá la configuración del puerto."
            )

        argumentos = construir_argumentos(
            binario,
            Path(modelo["ruta"]),
            agente["motor"],
            host=self._host,
            port=self._port,
            embedding=self._embedding,
        )

        LOG_DIR.mkdir(parents=True, exist_ok=True)
        ruta_log = LOG_DIR / self._log_name

        if ruta_log.exists() and ruta_log.stat().st_size > LOG_MAX_BYTES:
            ruta_log.replace(ruta_log.with_name(ruta_log.name + ".1"))

        encabezado = (
            f"\n=== {datetime.now().isoformat(timespec='seconds')} "
            f"agente={agente['id']} ===\n{' '.join(argumentos)}\n"
        )
        proceso = subprocess.Popen(
            argumentos,
            cwd=str(binario.parent),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            env=_entorno_proceso(),
            text=True,
            encoding="utf-8",
            errors="replace",
            **_opciones_proceso(),
        )
        salida = getattr(proceso, "stdout", None)
        if salida is not None:
            self._lector_log = threading.Thread(
                target=self._registrar_salida,
                args=(salida, ruta_log, encabezado),
                name="llama-server-log",
                daemon=True,
            )
            self._lector_log.start()

        with self._mu:
            self._proceso = proceso
            self._modelo = agente["modelo"]
            self._huella = huella_de(agente)
            self._listo = False

    @staticmethod
    def _registrar_salida(salida, ruta_log: Path, encabezado: str) -> None:
        try:
            with ruta_log.open("a", encoding="utf-8") as registro:
                registro.write(encabezado)
                registro.flush()
                for linea in salida:
                    registro.write(linea)
                    registro.flush()
                    resumen = resumen_llama_linea(linea)
                    if resumen:
                        if resumen.startswith(("Error del motor:", "No hay memoria suficiente")):
                            logger.warning("[llama.cpp] %s", resumen)
                        else:
                            logger.info("[llama.cpp] %s", resumen)
        finally:
            salida.close()

    def _esperar_listo(self) -> None:
        limite = time.monotonic() + STARTUP_TIMEOUT

        while time.monotonic() < limite:
            with self._mu:
                proceso = self._proceso

            if proceso is None:
                raise RuntimeError(
                    "El motor se detuvo mientras se estaba iniciando."
                )

            codigo = proceso.poll()

            if codigo is not None:
                self._detener_proceso()
                raise RuntimeError(
                    f"llama-server terminó al arrancar (código {codigo}). "
                    f"Últimas líneas del log:\n{self._cola_log()}"
                )

            if _health_ok(self.url):
                with self._mu:
                    self._listo = True
                return

            time.sleep(0.5)

        self._detener_proceso()
        raise RuntimeError(
            f"Pasaron {STARTUP_TIMEOUT} s y el modelo no terminó de cargar. "
            f"Últimas líneas del log:\n{self._cola_log()}"
        )

    def _cola_log(self, lineas: int = 15) -> str:
        ruta = LOG_DIR / self._log_name

        try:
            with ruta.open("rb") as f:
                f.seek(0, os.SEEK_END)
                f.seek(max(0, f.tell() - 8192))
                texto = f.read().decode("utf-8", errors="replace")
        except OSError:
            return "(no hay log)"

        return "\n".join(texto.splitlines()[-lineas:])

    # -- Parada -------------------------------------------------------------

    def _detener_proceso(self) -> bool:
        """Mata el proceso actual si lo hay. Devuelve True si había uno vivo."""
        with self._mu:
            proceso = self._proceso
            self._proceso = None
            self._modelo = None
            self._huella = None
            self._listo = False

        if proceso is None or proceso.poll() is not None:
            return False

        proceso.terminate()

        try:
            proceso.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proceso.kill()
            proceso.wait()

        if self._lector_log is not None and self._lector_log is not threading.current_thread():
            self._lector_log.join(timeout=2)
            self._lector_log = None

        return True

    def detener(self) -> dict:
        """Detiene el motor. No espera a `_op`: puede cancelar un arranque."""
        habia = self._detener_proceso()

        if habia:
            logger.info("Motor de IA detenido.")

        return {
            "mensaje": (
                "Motor de inferencia detenido."
                if habia
                else "El motor ya está detenido."
            ),
            **self.estado(),
        }


motor = MotorInferencia()
