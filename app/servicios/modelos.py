# app/servicios/modelos.py
"""Catálogo de archivos GGUF disponibles en la carpeta de modelos."""
import asyncio
import os
import re
import shutil
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from urllib.parse import quote, urljoin, urlsplit

import httpx

from app.nucleo import config
from app.nucleo.registro import logger

from app.servicios.configuracion_chat import ConfiguracionChat


class ErrorModelos(Exception):
    """No se pudo leer la carpeta de modelos."""

    def __init__(self, mensaje: str, estado: int = 503):
        super().__init__(mensaje)
        self.estado = estado


@dataclass(frozen=True)
class ModeloGguf:
    nombre: str
    ruta: str
    tamano_bytes: int


class CatalogoGguf:
    """Lista los GGUF recorriendo la carpeta y recuerda el resultado unos segundos.

    Recorrer una carpeta de red en cada consulta es lento. Las llamadas son
    bloqueantes: desde código asíncrono usar `asyncio.to_thread`.
    """

    def __init__(self):
        self._candado = threading.Lock()
        self._cache: tuple[Path, list[ModeloGguf]] | None = None
        self._instante = 0.0

    def listar(self, directorio: Path, segundos_cache: float, refrescar: bool = False) -> list[ModeloGguf]:
        with self._candado:
            vigente = (
                self._cache is not None
                and self._cache[0] == directorio
                and time.monotonic() - self._instante < segundos_cache
            )
            if refrescar or not vigente:
                self._cache = (directorio, self._escanear(directorio))
                self._instante = time.monotonic()
            return list(self._cache[1])

    def invalidar(self):
        """Fuerza a que la siguiente consulta vuelva a recorrer los archivos."""
        with self._candado:
            self._cache = None
            self._instante = 0.0

    @staticmethod
    def _escanear(directorio: Path) -> list[ModeloGguf]:
        if not directorio.is_dir():
            raise ErrorModelos(f"No se puede acceder al directorio de modelos: {directorio}")
        modelos = []
        try:
            for archivo in directorio.rglob("*.gguf"):
                if archivo.is_file():
                    modelos.append(ModeloGguf(
                        nombre=archivo.stem,
                        ruta=archivo.relative_to(directorio).as_posix(),
                        tamano_bytes=archivo.stat().st_size,
                    ))
        except OSError as fallo:
            raise ErrorModelos(f"No se pudo recorrer el directorio de modelos: {fallo}") from fallo
        return sorted(modelos, key=lambda modelo: (modelo.nombre.lower(), modelo.ruta))


catalogo_gguf = CatalogoGguf()


async def listar_modelos(config: ConfiguracionChat) -> list[ModeloGguf]:
    if config.directorio_modelos is None:
        raise ErrorModelos("No hay un directorio de modelos configurado.")
    return await asyncio.to_thread(
        catalogo_gguf.listar, config.directorio_modelos, config.cache_modelos_segundos,
    )


_DESCARGAS: dict[Path, asyncio.Lock] = {}
_REPO_HF = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9][A-Za-z0-9._-]*$")
_REVISION_HF = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,127}$")
_REDIRECCIONES = {301, 302, 303, 307, 308}
_DOMINIOS_HF = ("huggingface.co", "hf.co", "huggingfaceusercontent.com")


def _url_hf_confiable(url: str, inicial: bool = False) -> bool:
    try:
        destino = urlsplit(url)
        puerto = destino.port
    except ValueError:
        return False
    if destino.scheme != "https" or destino.username or destino.password:
        return False
    if puerto not in (None, 443) or not destino.hostname:
        return False
    host = destino.hostname.lower()
    if inicial:
        return host == "huggingface.co"
    return any(host == dominio or host.endswith("." + dominio) for dominio in _DOMINIOS_HF)


def _validar_descarga(repo_id, nombre_archivo, revision):
    if not isinstance(repo_id, str) or not _REPO_HF.fullmatch(repo_id):
        raise ErrorModelos("repo_id debe tener el formato usuario/repositorio.", 400)
    if any(parte in (".", "..") for parte in repo_id.split("/")):
        raise ErrorModelos("repo_id contiene una ruta inválida.", 400)
    if not isinstance(revision, str) or not _REVISION_HF.fullmatch(revision):
        raise ErrorModelos("revision no es válida.", 400)
    if any(parte in ("", ".", "..") for parte in revision.split("/")):
        raise ErrorModelos("revision contiene una ruta inválida.", 400)
    if (
        not isinstance(nombre_archivo, str) or not nombre_archivo
        or len(nombre_archivo) > 240 or "\\" in nombre_archivo
        or any(caracter in nombre_archivo for caracter in '<>:"|?*\0')
        or not nombre_archivo.lower().endswith(".gguf")
    ):
        raise ErrorModelos("filename debe ser una ruta GGUF válida.", 400)
    ruta = PurePosixPath(nombre_archivo)
    if ruta.is_absolute() or any(
        parte in ("", ".", "..") or parte.endswith((" ", "."))
        for parte in nombre_archivo.split("/")
    ):
        raise ErrorModelos("filename contiene una ruta inválida.", 400)
    reservados_windows = {
        "CON", "PRN", "AUX", "NUL",
        *(f"COM{indice}" for indice in range(1, 10)),
        *(f"LPT{indice}" for indice in range(1, 10)),
    }
    if any(parte.split(".")[0].upper() in reservados_windows for parte in ruta.parts):
        raise ErrorModelos("filename contiene un nombre reservado.", 400)


async def _abrir_descarga(cliente, url):
    for _ in range(6):
        if not _url_hf_confiable(
            url, inicial=url.startswith("https://huggingface.co/"),
        ):
            raise ErrorModelos("La descarga redirigió a un dominio no permitido.", 502)
        respuesta = await cliente.send(cliente.build_request("GET", url), stream=True)
        if respuesta.status_code not in _REDIRECCIONES:
            return respuesta
        ubicacion = respuesta.headers.get("location")
        nueva_url = urljoin(str(respuesta.url), ubicacion or "")
        await respuesta.aclose()
        if not ubicacion or not _url_hf_confiable(nueva_url):
            raise ErrorModelos("La descarga redirigió a un destino no permitido.", 502)
        url = nueva_url
    raise ErrorModelos("La descarga excedió el límite de redirecciones.", 502)


async def descargar_modelo(
    repo_id: str, nombre_archivo: str, revision: str = "main",
) -> ModeloGguf:
    """Descarga un GGUF público de Hugging Face en el directorio configurado."""
    _validar_descarga(repo_id, nombre_archivo, revision)
    directorio = Path(config.MODELOS_DIR).expanduser()
    if not directorio.is_absolute():
        directorio = config.RAIZ / directorio
    directorio = directorio.resolve()
    destino = (directorio / Path(*PurePosixPath(nombre_archivo).parts)).resolve()
    try:
        dentro_del_directorio = (
            os.path.commonpath((str(directorio), str(destino))) == str(directorio)
        )
    except ValueError:
        dentro_del_directorio = False
    if not dentro_del_directorio:
        raise ErrorModelos("filename debe permanecer dentro de MODELOS_DIR.", 400)
    limite = config.MODELOS_MAX_DESCARGA_BYTES
    if type(limite) is not int or limite < 1:
        raise ErrorModelos("MODELOS_MAX_DESCARGA_BYTES debe ser un entero positivo.")

    bloqueo = _DESCARGAS.setdefault(destino, asyncio.Lock())
    async with bloqueo:
        if destino.exists():
            raise ErrorModelos("El archivo de destino ya existe.", 409)
        try:
            await asyncio.to_thread(destino.parent.mkdir, parents=True, exist_ok=True)
            espacio_disponible = await asyncio.to_thread(
                lambda: shutil.disk_usage(destino.parent).free,
            )
        except OSError as fallo:
            raise ErrorModelos("No se pudo preparar el directorio de modelos.") from fallo
        limite = min(limite, espacio_disponible)

        url = (
            "https://huggingface.co/"
            + quote(repo_id, safe="/")
            + "/resolve/"
            + quote(revision, safe="/")
            + "/"
            + quote(nombre_archivo, safe="/")
            + "?download=true"
        )
        temporal = None
        descargado = 0
        try:
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(connect=20, read=60, write=60, pool=10),
                follow_redirects=False,
            ) as cliente:
                respuesta = await _abrir_descarga(cliente, url)
                try:
                    if respuesta.status_code != 200:
                        estado = 404 if respuesta.status_code == 404 else (
                            403 if respuesta.status_code in (401, 403) else 502
                        )
                        raise ErrorModelos(
                            "Hugging Face no pudo entregar el archivo solicitado.", estado,
                        )
                    try:
                        longitud = int(respuesta.headers.get("content-length", "0"))
                    except ValueError as fallo:
                        raise ErrorModelos("Hugging Face devolvió un tamaño inválido.", 502) from fallo
                    if longitud < 0 or longitud > limite:
                        raise ErrorModelos(
                            "El archivo excede el límite de descarga o el espacio disponible.", 413,
                        )

                    descriptor, nombre_temporal = await asyncio.to_thread(
                        tempfile.mkstemp, prefix=".gguf-download-", suffix=".part",
                        dir=str(destino.parent),
                    )
                    os.close(descriptor)
                    temporal = Path(nombre_temporal)
                    with temporal.open("wb") as archivo:
                        async for fragmento in respuesta.aiter_raw(1024 * 1024):
                            descargado += len(fragmento)
                            if descargado > limite:
                                raise ErrorModelos(
                                    "El archivo excede el límite de descarga o el espacio disponible.",
                                    413,
                                )
                            await asyncio.to_thread(archivo.write, fragmento)
                        await asyncio.to_thread(archivo.flush)
                        await asyncio.to_thread(os.fsync, archivo.fileno())
                    if descargado == 0 or longitud and descargado != longitud:
                        raise ErrorModelos("La descarga quedó incompleta.", 502)
                    with temporal.open("rb") as archivo:
                        if archivo.read(4) != b"GGUF":
                            raise ErrorModelos("El archivo descargado no tiene formato GGUF.", 422)
                finally:
                    await respuesta.aclose()
            await asyncio.to_thread(os.replace, temporal, destino)
        except ErrorModelos:
            raise
        except (OSError, httpx.HTTPError) as fallo:
            logger.exception("No se pudo descargar el modelo desde Hugging Face.")
            raise ErrorModelos("No se pudo completar la descarga del modelo.", 502) from fallo
        finally:
            if temporal is not None:
                try:
                    await asyncio.to_thread(temporal.unlink, missing_ok=True)
                except OSError:
                    logger.exception("No se pudo limpiar el archivo temporal de descarga.")

        catalogo_gguf.invalidar()
        ruta_relativa = destino.relative_to(directorio).as_posix()
        return ModeloGguf(destino.stem, ruta_relativa, descargado)
