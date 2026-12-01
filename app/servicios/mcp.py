"""Registro y ciclo de vida de clientes MCP configurados localmente."""
import asyncio
from contextlib import AsyncExitStack
from dataclasses import dataclass
from pathlib import Path

import yaml
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from pydantic import AnyUrl

from app.nucleo import config
from app.nucleo.registro import logger


class ErrorMCP(Exception):
    """Error de configuración, conexión o invocación de un servidor MCP."""

    def __init__(self, mensaje: str, estado: int = 503):
        super().__init__(mensaje)
        self.estado = estado


@dataclass(frozen=True)
class ServidorMCP:
    """Definición validada de un servidor MCP local."""

    id: str
    comando: str
    argumentos: tuple[str, ...]
    entorno: dict[str, str] | None = None
    directorio: Path | None = None


@dataclass
class ConexionMCP:
    """Sesión activa y recursos necesarios para cerrarla correctamente."""

    stack: AsyncExitStack
    sesion: ClientSession
    bloqueo: asyncio.Lock


def cargar_servidores(ruta: Path | None = None) -> dict[str, ServidorMCP]:
    """Carga las definiciones confiables del archivo local de configuración."""
    ruta = ruta or config.MCP_CONFIG_PATH
    if not ruta.exists():
        return {}
    try:
        with ruta.open(encoding="utf-8") as archivo:
            datos = yaml.safe_load(archivo)
    except (OSError, yaml.YAMLError) as fallo:
        raise ErrorMCP("No se pudo leer la configuración MCP.", 503) from fallo
    if not isinstance(datos, dict) or set(datos) != {"servidores"} or not isinstance(datos["servidores"], list):
        raise ErrorMCP("config/mcp.yaml debe contener una lista 'servidores'.", 503)
    servidores = {}
    for entrada in datos["servidores"]:
        if not isinstance(entrada, dict) or set(entrada) - {"id", "command", "args", "env", "cwd"}:
            raise ErrorMCP("Cada servidor MCP debe definir id, command y opciones admitidas.", 503)
        identificador = entrada.get("id")
        comando = entrada.get("command")
        argumentos = entrada.get("args", [])
        entorno = entrada.get("env")
        directorio = entrada.get("cwd")
        if (
            not isinstance(identificador, str) or not identificador.strip()
            or identificador in servidores or not isinstance(comando, str) or not comando.strip()
            or not isinstance(argumentos, list)
            or not all(isinstance(valor, str) for valor in argumentos)
            or entorno is not None and (
                not isinstance(entorno, dict)
                or any(not isinstance(k, str) or not isinstance(v, str) for k, v in entorno.items())
            )
            or directorio is not None and not isinstance(directorio, str)
        ):
            raise ErrorMCP("La configuración de un servidor MCP es inválida o repetida.", 503)
        servidores[identificador] = ServidorMCP(
            identificador, comando, tuple(argumentos), entorno,
            Path(directorio).expanduser() if directorio else None,
        )
    return servidores


class GestorMCP:
    """Mantiene conexiones MCP solo para comandos declarados en la configuración local."""

    def __init__(self):
        self._conexiones: dict[str, ConexionMCP] = {}
        self._bloqueo = asyncio.Lock()

    async def listar(self):
        servidores = cargar_servidores()
        resultado = []
        for identificador in servidores:
            conexion = self._conexiones.get(identificador)
            conectado = False
            if conexion is not None:
                try:
                    async with conexion.bloqueo:
                        await asyncio.wait_for(conexion.sesion.send_ping(), timeout=2)
                    conectado = self._conexiones.get(identificador) is conexion
                except Exception:
                    logger.exception("Se perdió la conexión con el servidor MCP %s.", identificador)
                    try:
                        await self.desconectar(identificador)
                    except ErrorMCP:
                        logger.exception("No se pudo cerrar el servidor MCP %s tras perderlo.", identificador)
            resultado.append({"id": identificador, "conectado": conectado})
        return resultado

    async def conectar(self, identificador):
        servidores = cargar_servidores()
        servidor = servidores.get(identificador)
        if servidor is None:
            raise ErrorMCP("El servidor MCP no está registrado en config/mcp.yaml.", 404)
        async with self._bloqueo:
            existente = self._conexiones.get(identificador)
            if existente is not None:
                return {"id": identificador, "conectado": True}
            stack = AsyncExitStack()
            try:
                params = StdioServerParameters(
                    command=servidor.comando,
                    args=list(servidor.argumentos),
                    env=servidor.entorno,
                    cwd=servidor.directorio,
                )
                lectura, escritura = await stack.enter_async_context(stdio_client(params))
                sesion = await stack.enter_async_context(ClientSession(lectura, escritura))
                await sesion.initialize()
            except Exception as fallo:
                await stack.aclose()
                logger.exception("No se pudo conectar al servidor MCP %s.", identificador)
                raise ErrorMCP(f"No se pudo conectar al servidor MCP {identificador}.") from fallo
            self._conexiones[identificador] = ConexionMCP(stack, sesion, asyncio.Lock())
        return {"id": identificador, "conectado": True}

    async def desconectar(self, identificador):
        async with self._bloqueo:
            conexion = self._conexiones.get(identificador)
            if conexion is None:
                return {"id": identificador, "conectado": False}
            async with conexion.bloqueo:
                self._conexiones.pop(identificador, None)
                try:
                    await conexion.stack.aclose()
                except Exception as fallo:
                    logger.exception("No se pudo cerrar el servidor MCP %s.", identificador)
                    raise ErrorMCP("No se pudo cerrar el servidor MCP.") from fallo
        return {"id": identificador, "conectado": False}

    def _conexion(self, identificador):
        conexion = self._conexiones.get(identificador)
        if conexion is None:
            raise ErrorMCP("El servidor MCP no está conectado.", 409)
        return conexion

    async def _listar_paginado(self, identificador, metodo, atributo):
        conexion = self._conexion(identificador)
        try:
            async with conexion.bloqueo:
                elementos = []
                cursor = None
                for _ in range(100):
                    resultado = await getattr(conexion.sesion, metodo)(cursor=cursor)
                    elementos.extend(getattr(resultado, atributo))
                    cursor = resultado.nextCursor
                    if cursor is None:
                        return [elemento.model_dump(mode="json") for elemento in elementos]
                raise ErrorMCP("El servidor MCP excedió el límite de páginas.")
        except ErrorMCP:
            raise
        except Exception as fallo:
            logger.exception("Falló la consulta MCP %s en %s.", metodo, identificador)
            raise ErrorMCP("No se pudo consultar la capacidad MCP.") from fallo

    async def herramientas(self, identificador):
        return await self._listar_paginado(identificador, "list_tools", "tools")

    async def recursos(self, identificador):
        return await self._listar_paginado(identificador, "list_resources", "resources")

    async def prompts(self, identificador):
        return await self._listar_paginado(identificador, "list_prompts", "prompts")

    async def ejecutar_herramienta(self, identificador, nombre, argumentos):
        conexion = self._conexion(identificador)
        try:
            async with conexion.bloqueo:
                resultado = await conexion.sesion.call_tool(nombre, argumentos)
            return resultado.model_dump(mode="json")
        except Exception as fallo:
            logger.exception("Falló una llamada de herramienta MCP en %s.", identificador)
            raise ErrorMCP("No se pudo ejecutar la herramienta MCP.") from fallo

    async def leer_recurso(self, identificador, uri):
        conexion = self._conexion(identificador)
        try:
            destino = AnyUrl(uri)
            async with conexion.bloqueo:
                resultado = await conexion.sesion.read_resource(destino)
            return resultado.model_dump(mode="json")
        except Exception as fallo:
            logger.exception("Falló la lectura de un recurso MCP en %s.", identificador)
            raise ErrorMCP("No se pudo leer el recurso MCP.", 400) from fallo

    async def obtener_prompt(self, identificador, nombre, argumentos):
        conexion = self._conexion(identificador)
        try:
            async with conexion.bloqueo:
                resultado = await conexion.sesion.get_prompt(nombre, argumentos)
            return resultado.model_dump(mode="json")
        except Exception as fallo:
            logger.exception("Falló la consulta de un prompt MCP en %s.", identificador)
            raise ErrorMCP("No se pudo obtener el prompt MCP.") from fallo

    async def cerrar(self):
        for identificador in list(self._conexiones):
            try:
                await self.desconectar(identificador)
            except ErrorMCP:
                logger.exception("Falló el cierre del servidor MCP %s.", identificador)


gestor = GestorMCP()
