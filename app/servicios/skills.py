"""Catálogo de skills y ejecución de un conjunto reducido de herramientas seguras."""
import asyncio
import fnmatch
import ipaddress
import json
import os
import re
import socket
import sqlite3
import time
from contextlib import closing
from html.parser import HTMLParser
from pathlib import Path, PurePosixPath, PureWindowsPath
from urllib.parse import urljoin, urlsplit, urlunsplit

import httpx
import regex
import yaml

from app.nucleo import config
from app.nucleo.registro import logger
from app.nucleo.ruta_portable import RutaPortable
from app.servicios import memoria
from app.servicios import workspaces


class ErrorSkill(Exception):
    """Error de catálogo, autorización o ejecución de una skill."""

    def __init__(self, mensaje: str, estado: int = 400, *, codigo: str = "error_skill"):
        super().__init__(mensaje)
        self.estado = estado
        self.codigo = codigo


_ID = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_HERRAMIENTAS = {
    "archivos_listar": {
        "type": "function",
        "function": {
            "name": "archivos_listar",
            "description": "Lista entradas de una carpeta dentro del directorio de trabajo permitido.",
            "parameters": {
                "type": "object",
                "properties": {
                    "ruta": {
                        "type": "string",
                        "description": (
                            "Ruta relativa dentro del workspace ya seleccionado. Para listar su raíz, "
                            "omite ruta o usa '.'. No incluyas el nombre o ID para identificar el workspace."
                        ),
                    },
                },
                "additionalProperties": False,
            },
        },
    },
    "archivos_leer": {
        "type": "function",
        "function": {
            "name": "archivos_leer",
            "description": "Lee texto UTF-8 de un archivo dentro del directorio de trabajo permitido.",
            "parameters": {
                "type": "object",
                "properties": {
                    "ruta": {"type": "string", "description": "Ruta del archivo relativa al workspace seleccionado."},
                    "linea_inicio": {"type": "integer", "minimum": 1},
                    "linea_fin": {
                        "type": "integer", "minimum": 1,
                        "description": "Línea final inclusiva; el rango puede tener como máximo 500 líneas.",
                    },
                },
                "required": ["ruta"],
                "additionalProperties": False,
            },
        },
    },
    "archivos_glob": {
        "type": "function",
        "function": {
            "name": "archivos_glob",
            "description": "Busca archivos por patrón glob relativo dentro del workspace seleccionado.",
            "parameters": {
                "type": "object",
                "properties": {
                    "patron": {"type": "string", "description": "Patrón, por ejemplo **/*.py."},
                    "ruta": {"type": "string", "description": "Subdirectorio relativo; omítelo o usa '.' para la raíz."},
                    "limite": {"type": "integer", "minimum": 1, "maximum": 200},
                },
                "required": ["patron"],
                "additionalProperties": False,
            },
        },
    },
    "archivos_buscar": {
        "type": "function",
        "function": {
            "name": "archivos_buscar",
            "description": "Busca texto literal en archivos UTF-8 del workspace, sin ejecutar código.",
            "parameters": {
                "type": "object",
                "properties": {
                    "consulta": {"type": "string", "minLength": 1, "maxLength": 500, "description": "Texto literal a buscar."},
                    "ruta": {"type": "string", "description": "Subdirectorio relativo; omítelo o usa '.' para la raíz."},
                    "patron": {"type": "string", "description": "Filtro glob relativo al subdirectorio indicado por ruta."},
                    "sensible_a_mayusculas": {"type": "boolean"},
                    "limite": {"type": "integer", "minimum": 1, "maximum": 100},
                },
                "required": ["consulta"],
                "additionalProperties": False,
            },
        },
    },
    "archivos_grep": {
        "type": "function",
        "function": {
            "name": "archivos_grep",
            "description": "Busca líneas por expresión regular segura en archivos de texto del workspace.",
            "parameters": {
                "type": "object",
                "properties": {
                    "expresion": {"type": "string", "description": "Expresión regular de hasta 256 caracteres."},
                    "ruta": {"type": "string", "description": "Subdirectorio relativo; omítelo o usa '.' para la raíz."},
                    "filtro_glob": {"type": "string", "description": "Filtro glob relativo al subdirectorio indicado por ruta."},
                    "sensible_a_mayusculas": {"type": "boolean"},
                    "limite": {"type": "integer", "minimum": 1, "maximum": 100},
                },
                "required": ["expresion"],
                "additionalProperties": False,
            },
        },
    },
    "web_fetch": {
        "type": "function",
        "function": {
            "name": "web_fetch",
            "description": "Obtiene texto de una URL pública HTTP/HTTPS, sujeta a la política de la skill web.",
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "URL pública HTTP/HTTPS."},
                },
                "required": ["url"],
                "additionalProperties": False,
            },
        },
    },
    "web_search": {
        "type": "function",
        "function": {
            "name": "web_search",
            "description": "Busca páginas con la instancia SearXNG configurada y devuelve títulos, URLs y extractos.",
            "parameters": {
                "type": "object",
                "properties": {
                    "consulta": {"type": "string", "minLength": 1, "maxLength": 500, "description": "Consulta de búsqueda, sin datos privados."},
                    "limite": {"type": "integer", "minimum": 1, "maximum": 10},
                },
                "required": ["consulta"],
                "additionalProperties": False,
            },
        },
    },
    "memoria_buscar": {
        "type": "function",
        "function": {
            "name": "memoria_buscar",
            "description": "Busca recuerdos textuales del agente.",
            "parameters": {
                "type": "object",
                "properties": {
                    "consulta": {"type": "string", "minLength": 1, "maxLength": 500},
                    "tipo": {"type": "string", "enum": ["corto", "largo"]},
                    "limite": {"type": "integer", "minimum": 1, "maximum": 50},
                },
                "required": ["consulta"],
                "additionalProperties": False,
            },
        },
    },
    "memoria_guardar": {
        "type": "function",
        "function": {
            "name": "memoria_guardar",
            "description": "Guarda un recuerdo solicitado para el agente actual.",
            "parameters": {
                "type": "object",
                "properties": {
                    "contenido": {"type": "string", "minLength": 1, "maxLength": 20000},
                    "tipo": {"type": "string", "enum": ["corto", "largo"]},
                    "metadatos": {"type": "object"},
                },
                "required": ["contenido"],
                "additionalProperties": False,
            },
        },
    },
}
_MAX_ENTRADAS_DIRECTORIO = 200
_MAX_BYTES_ARCHIVO = 128 * 1024
_MAX_LINEAS_LECTURA = 500
_HERRAMIENTAS_ARCHIVOS = frozenset({
    "archivos_listar", "archivos_leer", "archivos_glob", "archivos_buscar",
    "archivos_grep",
})
_DIRECTORIOS_OMITIDOS_BUSQUEDA = frozenset({
    ".git", ".venv", ".venv-linux", "venv", "node_modules", "__pycache__",
})
_MAX_ENTRADAS_EXPLORACION = 5000
_MAX_ARCHIVOS_BUSQUEDA = 500
_MAX_BYTES_ARCHIVO_BUSQUEDA = 256 * 1024
_MAX_BYTES_TOTALES_BUSQUEDA = 16 * 1024 * 1024
_MAX_RESULTADOS_GLOB = 200
_MAX_RESULTADOS_BUSQUEDA = 100
_MAX_FRAGMENTO_BUSQUEDA = 240
_MAX_EXPRESION_GREP = 256
_MAX_TIEMPO_GREP = 2.0
_MAX_REDIRECCIONES_WEB = 5
_MAX_BYTES_RESPUESTA_WEB = 512 * 1024
_MAX_TEXTO_RESPUESTA_WEB = 16_000
_TIMEOUT_DNS_WEB = 3
_MAX_RESULTADOS_WEB = 10


def _normalizar_host(host):
    if not isinstance(host, str) or not host or host != host.strip() or "*" in host:
        raise ValueError("Host inválido.")
    if host.endswith("."):
        host = host[:-1]
    if not host or host.endswith(".") or len(host) > 253:
        raise ValueError("Host inválido.")
    try:
        return ipaddress.ip_address(host).compressed.lower()
    except ValueError:
        try:
            normalizado = host.encode("idna").decode("ascii").lower()
        except UnicodeError as fallo:
            raise ValueError("Host inválido.") from fallo
        etiqueta = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
        if any(not etiqueta.fullmatch(parte) for parte in normalizado.split(".")):
            raise ValueError("Host inválido.")
        return normalizado


class _ExtractorTextoHTML(HTMLParser):
    _ETIQUETAS_BLOQUE = frozenset({
        "address", "article", "aside", "blockquote", "br", "dd", "div", "dl",
        "dt", "fieldset", "figcaption", "figure", "footer", "form", "h1", "h2",
        "h3", "h4", "h5", "h6", "header", "hr", "li", "main", "nav", "ol",
        "p", "pre", "section", "table", "td", "th", "tr", "ul",
    })

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.partes = []
        self._ocultos = 0

    def handle_starttag(self, tag, atributos):
        if tag in {"script", "style"}:
            self._ocultos += 1
        elif not self._ocultos and tag in self._ETIQUETAS_BLOQUE:
            self.partes.append("\n")

    def handle_endtag(self, tag):
        if tag in {"script", "style"} and self._ocultos:
            self._ocultos -= 1
        elif not self._ocultos and tag in self._ETIQUETAS_BLOQUE:
            self.partes.append("\n")

    def handle_data(self, datos):
        if not self._ocultos:
            self.partes.append(datos)


def _texto_web(texto, tipo):
    if tipo in {"text/html", "application/xhtml+xml"}:
        extractor = _ExtractorTextoHTML()
        extractor.feed(texto)
        extractor.close()
        texto = "\n".join(
            linea.strip() for linea in "".join(extractor.partes).splitlines()
            if linea.strip()
        )
    return texto


def _normalizar_url_web(url):
    if (
        not isinstance(url, str) or not url.strip() or len(url) > 2048
        or any(ord(caracter) < 32 for caracter in url)
    ):
        raise ErrorSkill("url debe ser una URL HTTP/HTTPS válida de hasta 2048 caracteres.")
    try:
        partes = urlsplit(url.strip())
        host_original = partes.hostname
        puerto = partes.port
    except ValueError as fallo:
        raise ErrorSkill("url no es válida.") from fallo
    esquema = partes.scheme.lower()
    if (
        esquema not in {"http", "https"} or not host_original
        or partes.username is not None or partes.password is not None
    ):
        raise ErrorSkill("Solo se admiten URLs HTTP/HTTPS sin credenciales.", 403)
    try:
        host = _normalizar_host(host_original)
    except ValueError as fallo:
        raise ErrorSkill("url contiene un host inválido.") from fallo
    puerto_predeterminado = 443 if esquema == "https" else 80
    if puerto not in (None, puerto_predeterminado):
        raise ErrorSkill("No se permiten puertos web no estándar.", 403)
    host_url = f"[{host}]" if ":" in host else host
    netloc = host_url if puerto is None else f"{host_url}:{puerto}"
    url_normalizada = urlunsplit((
        esquema, netloc, partes.path or "/", partes.query, "",
    ))
    return url_normalizada, host, puerto_predeterminado


async def _validar_destino_web(url, dominios_permitidos):
    url_normalizada, host, puerto = _normalizar_url_web(url)
    if dominios_permitidos and host not in dominios_permitidos:
        raise ErrorSkill("El host no está autorizado para web_fetch.", 403)
    try:
        direccion = ipaddress.ip_address(host)
    except ValueError:
        try:
            respuestas = await asyncio.wait_for(
                asyncio.to_thread(
                    socket.getaddrinfo, host, puerto, 0, socket.SOCK_STREAM,
                ),
                timeout=_TIMEOUT_DNS_WEB,
            )
        except asyncio.TimeoutError as fallo:
            raise ErrorSkill("Se agotó el tiempo al resolver el host autorizado.", 504) from fallo
        except OSError as fallo:
            raise ErrorSkill("No se pudo resolver el host autorizado.", 502) from fallo
        direcciones = list(dict.fromkeys(
            ipaddress.ip_address(respuesta[4][0]) for respuesta in respuestas
        ))
    else:
        direcciones = [direccion]
    if not direcciones or any(
        not direccion.is_global or direccion.is_multicast or direccion.is_reserved
        for direccion in direcciones
    ):
        raise ErrorSkill("El host debe resolver únicamente a direcciones IP públicas.", 403)
    return url_normalizada, host, direcciones[0]


async def _web_fetch(argumentos, dominios_permitidos):
    if set(argumentos) != {"url"}:
        raise ErrorSkill("web_fetch requiere únicamente el argumento url.")
    url = argumentos["url"]
    try:
        for redirecciones in range(_MAX_REDIRECCIONES_WEB + 1):
            url, host, direccion = await _validar_destino_web(url, dominios_permitidos)
            partes_url = urlsplit(url)
            ip_url = f"[{direccion}]" if direccion.version == 6 else str(direccion)
            url_conexion = urlunsplit((partes_url.scheme, ip_url, partes_url.path, partes_url.query, ""))
            # La conexión usa la IP validada; Host y TLS conservan el nombre original.
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(10.0, connect=3.0),
                follow_redirects=False,
                trust_env=False,
                headers={"Accept": "text/html, application/xhtml+xml, text/plain, application/json"},
            ) as cliente:
                async with cliente.stream(
                    "GET", url_conexion, headers={"Host": partes_url.netloc},
                    extensions={"sni_hostname": host},
                ) as respuesta:
                    if respuesta.status_code in {301, 302, 303, 307, 308}:
                        if redirecciones == _MAX_REDIRECCIONES_WEB:
                            raise ErrorSkill("La URL superó el máximo de 5 redirecciones.", 502)
                        ubicacion = respuesta.headers.get("location")
                        if not ubicacion:
                            raise ErrorSkill("El servidor devolvió una redirección sin destino.", 502)
                        url = urljoin(url, ubicacion)
                        continue
                    if not 200 <= respuesta.status_code < 300:
                        raise ErrorSkill(
                            f"El servidor web respondió HTTP {respuesta.status_code}.", 502,
                        )
                    tipo = respuesta.headers.get("content-type", "").split(";", 1)[0].strip().lower()
                    if tipo not in {
                        "text/html", "application/xhtml+xml", "text/plain", "application/json",
                    }:
                        raise ErrorSkill("El tipo de contenido web no está permitido.", 415)
                    longitud = respuesta.headers.get("content-length")
                    if longitud is not None:
                        try:
                            if int(longitud) > _MAX_BYTES_RESPUESTA_WEB:
                                raise ErrorSkill("La respuesta web supera 512 KiB.", 413)
                        except ValueError:
                            pass
                    partes = []
                    total = 0
                    async for bloque in respuesta.aiter_bytes():
                        total += len(bloque)
                        if total > _MAX_BYTES_RESPUESTA_WEB:
                            raise ErrorSkill("La respuesta web supera 512 KiB.", 413)
                        partes.append(bloque)
                    try:
                        texto = b"".join(partes).decode(respuesta.encoding or "utf-8")
                    except (LookupError, UnicodeDecodeError) as fallo:
                        raise ErrorSkill("La respuesta web no usa una codificación de texto válida.", 415) from fallo
                    texto = _texto_web(texto, tipo)
                    truncado = len(texto) > _MAX_TEXTO_RESPUESTA_WEB
                    return {
                        "url": url,
                        "content_type": tipo,
                        "contenido": texto[:_MAX_TEXTO_RESPUESTA_WEB],
                        "truncado": truncado,
                    }
    except httpx.TimeoutException as fallo:
        logger.warning("web_fetch agotó el tiempo de espera (%s).", type(fallo).__name__)
        raise ErrorSkill("La solicitud web superó el tiempo máximo.", 504) from fallo
    except httpx.RequestError as fallo:
        logger.warning("web_fetch falló por un error de red (%s).", type(fallo).__name__)
        raise ErrorSkill("No se pudo completar la solicitud web.", 502) from fallo
    raise ErrorSkill("No se pudo completar la solicitud web.", 502)


def _url_searxng(valor):
    if not isinstance(valor, str) or not valor.strip() or len(valor) > 2048:
        raise ValueError("searxng_url debe ser una URL HTTP/HTTPS no vacía.")
    try:
        partes = urlsplit(valor.strip())
        puerto = partes.port
    except ValueError as fallo:
        raise ValueError("searxng_url no es válida.") from fallo
    if (
        partes.scheme not in {"http", "https"} or not partes.hostname
        or partes.username is not None or partes.password is not None
        or partes.query or partes.fragment or puerto == 0
        or any(ord(caracter) < 32 for caracter in valor)
    ):
        raise ValueError("searxng_url debe ser HTTP/HTTPS sin credenciales, query ni fragmento.")
    try:
        _normalizar_host(partes.hostname)
    except ValueError as fallo:
        raise ValueError("searxng_url contiene un host inválido.") from fallo
    return valor.strip().rstrip("/")


async def _web_search(argumentos, searxng_url):
    if set(argumentos) - {"consulta", "limite"}:
        raise ErrorSkill("Argumentos inválidos para web_search.")
    consulta = argumentos.get("consulta")
    limite = argumentos.get("limite", 5)
    if not isinstance(consulta, str) or not consulta.strip() or len(consulta) > 500:
        raise ErrorSkill("consulta debe ser texto no vacío de hasta 500 caracteres.")
    if type(limite) is not int or not 1 <= limite <= _MAX_RESULTADOS_WEB:
        raise ErrorSkill("limite debe ser un entero entre 1 y 10.")
    if searxng_url is None:
        raise ErrorSkill("Configura searxng_url en la skill web antes de usar web_search.", 503)
    try:
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(10.0, connect=3.0), follow_redirects=False, trust_env=False,
        ) as cliente:
            async with cliente.stream(
                "GET", searxng_url + "/search",
                params={"q": consulta.strip(), "format": "json"},
                headers={"Accept": "application/json"},
            ) as respuesta:
                if respuesta.status_code == 403:
                    raise ErrorSkill("SearXNG rechazó la búsqueda; verifica que el formato JSON esté habilitado.", 502)
                if respuesta.status_code != 200:
                    raise ErrorSkill(f"SearXNG respondió HTTP {respuesta.status_code}.", 502)
                partes = []
                total = 0
                async for bloque in respuesta.aiter_bytes():
                    total += len(bloque)
                    if total > _MAX_BYTES_RESPUESTA_WEB:
                        raise ErrorSkill("La respuesta de SearXNG supera 512 KiB.", 502)
                    partes.append(bloque)
        try:
            datos = json.loads(b"".join(partes))
        except (json.JSONDecodeError, UnicodeDecodeError) as fallo:
            raise ErrorSkill("SearXNG devolvió JSON inválido.", 502) from fallo
        if not isinstance(datos, dict) or not isinstance(datos.get("results"), list):
            raise ErrorSkill("SearXNG devolvió resultados inválidos.", 502)
        resultados = []
        omitidos = 0
        for item in datos["results"]:
            if not isinstance(item, dict) or not isinstance(item.get("title"), str):
                omitidos += 1
                continue
            try:
                url, _, _ = _normalizar_url_web(item.get("url"))
            except ErrorSkill:
                omitidos += 1
                continue
            descripcion = item.get("content", "")
            if not isinstance(descripcion, str):
                descripcion = ""
            resultados.append({
                "titulo": item["title"][:300], "url": url, "extracto": descripcion[:1000],
            })
            if len(resultados) == limite:
                break
        return {"resultados": resultados, "omitidos": omitidos}
    except httpx.TimeoutException as fallo:
        logger.warning("SearXNG agotó el tiempo de espera (%s).", type(fallo).__name__)
        raise ErrorSkill("La búsqueda en SearXNG superó el tiempo máximo.", 504) from fallo
    except httpx.RequestError as fallo:
        logger.warning("SearXNG falló por un error de red (%s).", type(fallo).__name__)
        raise ErrorSkill("No se pudo conectar con SearXNG.", 502) from fallo


def _habilitaciones():
    try:
        config.DATA_DIR.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(config.DATA_DIR / "skills.sqlite3", timeout=5)) as conexion, conexion:
            conexion.execute(
                "CREATE TABLE IF NOT EXISTS habilitaciones (id TEXT PRIMARY KEY, activa INTEGER NOT NULL)"
            )
            return dict(conexion.execute("SELECT id, activa FROM habilitaciones").fetchall())
    except (OSError, sqlite3.Error) as fallo:
        logger.exception("No se pudieron leer las habilitaciones de skills.")
        raise ErrorSkill("No se pudo consultar el estado de las skills.", 503) from fallo


def _cargar_catalogo():
    if not config.SKILLS_DIR.is_dir():
        return {}
    try:
        archivos = sorted(config.SKILLS_DIR.glob("*.yaml"))
        catalogo = {}
        estado = _habilitaciones()
        for archivo in archivos:
            with archivo.open(encoding="utf-8") as entrada:
                datos = yaml.safe_load(entrada)
            if not isinstance(datos, dict) or set(datos) - {
                "id", "nombre", "descripcion", "instrucciones", "herramientas", "habilitada",
                "dominios_permitidos", "searxng_url",
            }:
                raise ValueError(f"{archivo.name}: campos de skill inválidos.")
            identificador = datos.get("id")
            herramientas = datos.get("herramientas", [])
            dominios = datos.get("dominios_permitidos", [])
            if not isinstance(dominios, list):
                raise ValueError(f"{archivo.name}: dominios_permitidos debe ser una lista.")
            try:
                dominios_normalizados = [_normalizar_host(host) for host in dominios]
                searxng_url = datos.get("searxng_url")
                if searxng_url is not None:
                    searxng_url = _url_searxng(searxng_url)
            except ValueError as fallo:
                raise ValueError(f"{archivo.name}: configuración web inválida: {fallo}") from fallo
            if (
                not isinstance(identificador, str) or not _ID.fullmatch(identificador)
                or identificador in catalogo or identificador != archivo.stem
                or not isinstance(datos.get("nombre"), str)
                or not isinstance(datos.get("descripcion"), str)
                or not isinstance(datos.get("instrucciones"), str)
                or not datos["instrucciones"].strip()
                or not isinstance(herramientas, list)
                or any(nombre not in _HERRAMIENTAS for nombre in herramientas)
                or type(datos.get("habilitada", True)) is not bool
                or "dominios_permitidos" in datos and identificador != "web"
                or "searxng_url" in datos and identificador != "web"
                or len(set(dominios_normalizados)) != len(dominios_normalizados)
            ):
                raise ValueError(f"{archivo.name}: configuración de skill inválida.")
            catalogo[identificador] = {
                **datos,
                "dominios_permitidos": dominios_normalizados,
                "searxng_url": searxng_url,
                "habilitada": bool(estado.get(identificador, datos.get("habilitada", True))),
            }
        return catalogo
    except (OSError, UnicodeError, yaml.YAMLError, ValueError) as fallo:
        logger.exception("No se pudo cargar el catálogo de skills.")
        raise ErrorSkill("No se pudo cargar el catálogo de skills.", 503) from fallo


def listar():
    """Devuelve metadatos públicos de todas las skills disponibles."""
    catalogo = _cargar_catalogo()
    return [
        {
            "id": item["id"], "nombre": item["nombre"], "descripcion": item["descripcion"],
            "habilitada": item["habilitada"], "herramientas": list(item["herramientas"]),
        }
        for item in catalogo.values()
    ]


def obtener(identificador):
    skill = _cargar_catalogo().get(identificador)
    if skill is None:
        return None
    return {
        "id": skill["id"], "nombre": skill["nombre"], "descripcion": skill["descripcion"],
        "instrucciones": skill["instrucciones"], "habilitada": skill["habilitada"],
        "herramientas": list(skill["herramientas"]),
    }


def configurar(identificador, habilitada):
    catalogo = _cargar_catalogo()
    if identificador not in catalogo:
        raise ErrorSkill("No existe la skill.", 404)
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    try:
        with closing(sqlite3.connect(config.DATA_DIR / "skills.sqlite3", timeout=5)) as conexion, conexion:
            conexion.execute(
                "CREATE TABLE IF NOT EXISTS habilitaciones (id TEXT PRIMARY KEY, activa INTEGER NOT NULL)"
            )
            conexion.execute(
                "INSERT INTO habilitaciones(id,activa) VALUES(?,?) "
                "ON CONFLICT(id) DO UPDATE SET activa=excluded.activa",
                (identificador, int(habilitada)),
            )
    except sqlite3.Error as fallo:
        logger.exception("No se pudo actualizar el estado de la skill %s.", identificador)
        raise ErrorSkill("No se pudo actualizar la skill.", 503) from fallo
    return obtener(identificador)


def listar_workspaces():
    """Lista ids y nombres de los workspaces configurados, sin revelar rutas."""
    try:
        if not config.API_KEY:
            raise ErrorSkill("Configure API_KEY para consultar los workspaces.", 403)
        return workspaces.listar()
    except workspaces.ErrorWorkspace as fallo:
        raise ErrorSkill(str(fallo), fallo.estado) from fallo


def resolver_workspace(identificador):
    """Devuelve el workspace registrado o traduce su error al contrato de skills."""
    try:
        return workspaces.resolver(identificador)
    except workspaces.ErrorWorkspace as fallo:
        codigo = "workspace_no_encontrado" if fallo.estado == 404 else "workspace_no_disponible"
        raise ErrorSkill(str(fallo), fallo.estado, codigo=codigo) from fallo


def _resolver_ruta_archivo(ruta, workspace_id):
    """Resuelve una ruta relativa dentro del workspace seleccionado."""
    if not isinstance(ruta, str) or not ruta.strip() or "\x00" in ruta:
        raise ErrorSkill("ruta debe ser un texto no vacío.", codigo="ruta_invalida")
    raiz = resolver_workspace(workspace_id).ruta
    windows = PureWindowsPath(ruta)
    if windows.is_absolute() or windows.drive:
        raise ErrorSkill(
            "La ruta debe ser relativa y no puede salir del directorio permitido.",
            403, codigo="ruta_fuera_workspace",
        )
    relativa = RutaPortable.convertir(ruta)
    if (
        relativa.is_absolute() or ".." in relativa.parts
    ):
        raise ErrorSkill(
            "La ruta debe ser relativa y no puede salir del directorio permitido.",
            403, codigo="ruta_fuera_workspace",
        )
    try:
        destino = (raiz / relativa).resolve(strict=True)
        destino.relative_to(raiz)
    except FileNotFoundError as fallo:
        raise ErrorSkill(
            "La ruta relativa solicitada no existe dentro del workspace seleccionado.",
            404, codigo="ruta_no_encontrada",
        ) from fallo
    except ValueError as fallo:
        raise ErrorSkill(
            "La ruta solicitada está fuera del directorio permitido.", 403, codigo="ruta_fuera_workspace",
        ) from fallo
    except (OSError, RuntimeError) as fallo:
        logger.exception("No se pudo resolver una ruta para las herramientas de archivos.")
        raise ErrorSkill("No se pudo acceder al directorio permitido.", 503, codigo="ruta_no_accesible") from fallo
    return raiz, destino


def _listar_archivos(argumentos, workspace_id):
    if set(argumentos) - {"ruta"}:
        raise ErrorSkill(
            "archivos_listar solo admite ruta relativa opcional; omítela para listar la raíz.",
            codigo="argumentos_invalidos",
        )
    try:
        _, directorio = _resolver_ruta_archivo(argumentos.get("ruta", "."), workspace_id)
    except ErrorSkill as fallo:
        if fallo.codigo not in ("ruta_no_encontrada", "ruta_invalida"):
            raise
        raise ErrorSkill(
            f"{fallo} Para listar la raíz, usa archivos_listar sin ruta o con ruta '.'. "
            "No uses el nombre ni el ID del workspace para indicar su raíz.",
            fallo.estado, codigo=fallo.codigo,
        ) from fallo
    if not directorio.is_dir():
        raise ErrorSkill("La ruta solicitada no es una carpeta.", 400, codigo="ruta_no_es_directorio")
    try:
        with os.scandir(directorio) as entradas:
            seleccionadas = []
            truncado = False
            for entrada in entradas:
                if len(seleccionadas) == _MAX_ENTRADAS_DIRECTORIO:
                    truncado = True
                    break
                if entrada.is_symlink():
                    tipo = "enlace"
                elif entrada.is_dir(follow_symlinks=False):
                    tipo = "directorio"
                elif entrada.is_file(follow_symlinks=False):
                    tipo = "archivo"
                else:
                    tipo = "otro"
                seleccionadas.append({"nombre": entrada.name, "tipo": tipo})
    except OSError as fallo:
        logger.exception("No se pudo listar la carpeta solicitada.")
        raise ErrorSkill("No se pudo listar la carpeta.", 503, codigo="carpeta_no_accesible") from fallo
    seleccionadas.sort(key=lambda entrada: entrada["nombre"].casefold())
    return {"ruta": argumentos.get("ruta", "."), "entradas": seleccionadas, "truncado": truncado}


def _leer_archivo(argumentos, workspace_id):
    if set(argumentos) - {"ruta", "linea_inicio", "linea_fin"}:
        raise ErrorSkill("Argumentos inválidos para archivos_leer.")
    inicio = argumentos.get("linea_inicio", 1)
    fin = argumentos.get("linea_fin")
    if (
        type(inicio) is not int or inicio < 1
        or fin is not None and (type(fin) is not int or fin < inicio or fin - inicio + 1 > _MAX_LINEAS_LECTURA)
    ):
        raise ErrorSkill("Rango de líneas inválido: usa enteros desde 1 y como máximo 500 líneas por llamada.")
    _, archivo = _resolver_ruta_archivo(argumentos.get("ruta"), workspace_id)
    if not archivo.is_file():
        raise ErrorSkill("La ruta solicitada no es un archivo regular.", 400)
    try:
        with archivo.open("rb") as contenido:
            datos = contenido.read(_MAX_BYTES_ARCHIVO + 1)
    except OSError as fallo:
        logger.exception("No se pudo leer el archivo solicitado.")
        raise ErrorSkill("No se pudo leer el archivo.", 503) from fallo
    if len(datos) > _MAX_BYTES_ARCHIVO:
        raise ErrorSkill("El archivo supera el límite de lectura de 128 KiB.", 413)
    try:
        texto = datos.decode("utf-8")
    except UnicodeDecodeError as fallo:
        raise ErrorSkill("El archivo no contiene texto UTF-8 válido.", 415) from fallo
    if "\x00" in texto:
        raise ErrorSkill("No se permiten archivos binarios.", 415)
    lineas = texto.splitlines(keepends=True)
    limite_fin = inicio + _MAX_LINEAS_LECTURA - 1 if fin is None else fin
    seleccion = lineas[inicio - 1:limite_fin]
    return {
        "ruta": argumentos["ruta"],
        "linea_inicio": inicio,
        "linea_fin": inicio + len(seleccion) - 1,
        "contenido": "".join(seleccion),
        "total_lineas": len(lineas),
        "truncado": limite_fin < len(lineas),
    }


def _validar_patron_glob(patron):
    if not isinstance(patron, str) or not patron.strip() or len(patron) > 256 or "\x00" in patron:
        raise ErrorSkill("patron debe ser un patrón relativo no vacío de hasta 256 caracteres.")
    normalizado = RutaPortable.normalizar(patron.strip())
    ruta_patron = PurePosixPath(normalizado)
    ruta_windows = PureWindowsPath(patron)
    if (
        ruta_patron.is_absolute() or ruta_windows.is_absolute() or ruta_windows.drive
        or ".." in ruta_patron.parts
    ):
        raise ErrorSkill("patron no puede salir del workspace.", 403)
    return ruta_patron.as_posix()


def _coincide_patron_glob(ruta, patron):
    partes_ruta = PurePosixPath(ruta).parts
    partes_patron = PurePosixPath(patron).parts
    posiciones = 1
    for segmento in partes_patron:
        if segmento == "**":
            if posiciones:
                primero = (posiciones & -posiciones).bit_length() - 1
                posiciones = ((1 << (len(partes_ruta) - primero + 1)) - 1) << primero
            continue
        siguientes = 0
        while posiciones:
            bit = posiciones & -posiciones
            indice = bit.bit_length() - 1
            posiciones ^= bit
            if (
                indice < len(partes_ruta)
                and fnmatch.fnmatchcase(partes_ruta[indice], segmento)
            ):
                siguientes |= 1 << (indice + 1)
        posiciones = siguientes
        if not posiciones:
            return False
    return bool(posiciones & (1 << len(partes_ruta)))


def _explorar_archivos(directorio, raiz):
    """Recorre archivos regulares sin seguir enlaces y con un tope de entradas."""
    pendientes = [directorio]
    archivos = []
    inspeccionadas = 0
    truncado = False
    while pendientes:
        actual = pendientes.pop()
        try:
            actual = actual.resolve(strict=True)
            actual.relative_to(raiz)
            if not actual.is_dir():
                continue
            subdirectorios = []
            with os.scandir(actual) as entradas:
                seleccionadas = []
                for entrada in entradas:
                    if inspeccionadas >= _MAX_ENTRADAS_EXPLORACION:
                        truncado = True
                        break
                    inspeccionadas += 1
                    seleccionadas.append(entrada)
                seleccionadas.sort(key=lambda entrada: entrada.name.casefold())
                for entrada in seleccionadas:
                    if entrada.is_symlink():
                        continue
                    if entrada.is_dir(follow_symlinks=False):
                        if entrada.name.casefold() not in _DIRECTORIOS_OMITIDOS_BUSQUEDA:
                            subdirectorios.append(Path(entrada.path))
                    elif entrada.is_file(follow_symlinks=False):
                        archivo = Path(entrada.path).resolve(strict=True)
                        try:
                            archivo.relative_to(raiz)
                        except ValueError:
                            continue
                        if archivo.is_file():
                            archivos.append(archivo)
        except ValueError:
            continue
        except (OSError, RuntimeError) as fallo:
            logger.exception("No se pudo explorar el workspace para buscar archivos.")
            raise ErrorSkill("No se pudo explorar el directorio.", 503) from fallo
        if truncado:
            break
        pendientes.extend(reversed(subdirectorios))
    archivos.sort(key=lambda archivo: archivo.relative_to(raiz).as_posix().casefold())
    return archivos, truncado


def _archivos_glob(argumentos, workspace_id):
    if set(argumentos) - {"patron", "ruta", "limite"}:
        raise ErrorSkill("Argumentos inválidos para archivos_glob.")
    patron = _validar_patron_glob(argumentos.get("patron"))
    limite = argumentos.get("limite", 100)
    if type(limite) is not int or not 1 <= limite <= _MAX_RESULTADOS_GLOB:
        raise ErrorSkill("limite debe ser un entero entre 1 y 200.")
    raiz, directorio = _resolver_ruta_archivo(argumentos.get("ruta", "."), workspace_id)
    if not directorio.is_dir():
        raise ErrorSkill("La ruta solicitada no es una carpeta.", 400)
    archivos, truncado = _explorar_archivos(directorio, raiz)
    resultados = []
    for archivo in archivos:
        relativa = archivo.relative_to(directorio).as_posix()
        if not _coincide_patron_glob(relativa, patron):
            continue
        if len(resultados) == limite:
            truncado = True
            break
        resultados.append(archivo.relative_to(raiz).as_posix())
    return {
        "ruta": argumentos.get("ruta", "."),
        "patron": patron,
        "archivos": resultados,
        "truncado": truncado,
    }


def _archivos_para_busqueda(raiz, directorio, filtro_glob):
    archivos, truncado = _explorar_archivos(directorio, raiz)
    if filtro_glob is not None:
        archivos = [
            archivo for archivo in archivos
            if _coincide_patron_glob(
                archivo.relative_to(directorio).as_posix(), filtro_glob,
            )
        ]
    if len(archivos) > _MAX_ARCHIVOS_BUSQUEDA:
        archivos = archivos[:_MAX_ARCHIVOS_BUSQUEDA]
        truncado = True
    return archivos, truncado


def _fragmento_busqueda(linea, indice):
    inicio = max(0, indice - _MAX_FRAGMENTO_BUSQUEDA // 3)
    fin = min(len(linea), inicio + _MAX_FRAGMENTO_BUSQUEDA)
    inicio = max(0, fin - _MAX_FRAGMENTO_BUSQUEDA)
    return ("..." if inicio else "") + linea[inicio:fin] + ("..." if fin < len(linea) else "")


def _buscar_texto(argumentos, workspace_id):
    permitidos = {
        "consulta", "ruta", "patron", "sensible_a_mayusculas", "limite",
    }
    if set(argumentos) - permitidos:
        raise ErrorSkill("Argumentos inválidos para archivos_buscar.")
    consulta = argumentos.get("consulta")
    if not isinstance(consulta, str) or not consulta.strip() or len(consulta) > 500 or "\x00" in consulta:
        raise ErrorSkill("consulta debe ser texto no vacío de hasta 500 caracteres.")
    sensible = argumentos.get("sensible_a_mayusculas", False)
    if not isinstance(sensible, bool):
        raise ErrorSkill("sensible_a_mayusculas debe ser booleano.")
    limite = argumentos.get("limite", 50)
    if type(limite) is not int or not 1 <= limite <= _MAX_RESULTADOS_BUSQUEDA:
        raise ErrorSkill("limite debe ser un entero entre 1 y 100.")
    patron = None
    if "patron" in argumentos:
        patron = _validar_patron_glob(argumentos["patron"])
    raiz, directorio = _resolver_ruta_archivo(argumentos.get("ruta", "."), workspace_id)
    if not directorio.is_dir():
        raise ErrorSkill("La ruta solicitada no es una carpeta.", 400)
    archivos, truncado = _archivos_para_busqueda(raiz, directorio, patron)
    consulta_comparable = consulta if sensible else consulta.casefold()
    resultados = []
    omitidos = 0
    bytes_leidos = 0
    revisados = 0
    mas_resultados = False
    for archivo in archivos:
        try:
            tamano = archivo.stat().st_size
            if tamano > _MAX_BYTES_ARCHIVO_BUSQUEDA:
                omitidos += 1
                continue
            if bytes_leidos + tamano > _MAX_BYTES_TOTALES_BUSQUEDA:
                truncado = True
                break
            with archivo.open("rb") as entrada:
                datos = entrada.read(_MAX_BYTES_ARCHIVO_BUSQUEDA + 1)
        except OSError as fallo:
            logger.exception("No se pudo leer un archivo durante la búsqueda.")
            raise ErrorSkill("No se pudo leer un archivo del workspace.", 503) from fallo
        bytes_leidos += len(datos)
        if len(datos) > _MAX_BYTES_ARCHIVO_BUSQUEDA or b"\x00" in datos:
            omitidos += 1
            continue
        try:
            texto = datos.decode("utf-8")
        except UnicodeDecodeError:
            omitidos += 1
            continue
        revisados += 1
        for numero, linea in enumerate(texto.splitlines(), 1):
            comparable = linea if sensible else linea.casefold()
            posicion = comparable.find(consulta_comparable)
            if posicion < 0:
                continue
            if len(resultados) == limite:
                truncado = True
                mas_resultados = True
                break
            indice = posicion
            if not sensible and len(linea) > _MAX_FRAGMENTO_BUSQUEDA:
                longitud = 0
                for indice, caracter in enumerate(linea):
                    longitud += len(caracter.casefold())
                    if longitud > posicion:
                        break
            fragmento = _fragmento_busqueda(linea, indice)
            resultados.append({
                "ruta": archivo.relative_to(raiz).as_posix(),
                "linea": numero,
                "texto": fragmento,
            })
        if mas_resultados:
            break
    return {
        "consulta": consulta,
        "resultados": resultados,
        "archivos_revisados": revisados,
        "archivos_omitidos": omitidos,
        "truncado": truncado,
    }


def _archivos_grep(argumentos, workspace_id):
    permitidos = {
        "expresion", "ruta", "filtro_glob", "sensible_a_mayusculas", "limite",
    }
    if set(argumentos) - permitidos:
        raise ErrorSkill("Argumentos inválidos para archivos_grep.")
    expresion = argumentos.get("expresion")
    if (
        not isinstance(expresion, str) or not expresion
        or len(expresion) > _MAX_EXPRESION_GREP or "\x00" in expresion
    ):
        raise ErrorSkill("expresion debe tener entre 1 y 256 caracteres.")
    sensible = argumentos.get("sensible_a_mayusculas", True)
    if not isinstance(sensible, bool):
        raise ErrorSkill("sensible_a_mayusculas debe ser booleano.")
    limite = argumentos.get("limite", 50)
    if type(limite) is not int or not 1 <= limite <= _MAX_RESULTADOS_BUSQUEDA:
        raise ErrorSkill("limite debe ser un entero entre 1 y 100.")
    try:
        flags = 0 if sensible else regex.IGNORECASE | regex.FULLCASE
        compilada = regex.compile(expresion, flags)
    except regex.error as fallo:
        raise ErrorSkill("expresion no es una expresión regular válida.") from fallo
    filtro_glob = None
    if "filtro_glob" in argumentos:
        filtro_glob = _validar_patron_glob(argumentos["filtro_glob"])
    raiz, directorio = _resolver_ruta_archivo(argumentos.get("ruta", "."), workspace_id)
    if not directorio.is_dir():
        raise ErrorSkill("La ruta solicitada no es una carpeta.", 400)
    fecha_limite = time.monotonic() + _MAX_TIEMPO_GREP
    archivos, truncado = _archivos_para_busqueda(raiz, directorio, filtro_glob)
    resultados = []
    omitidos = 0
    bytes_leidos = 0
    revisados = 0
    tiempo_agotado = False
    mas_resultados = False
    for archivo in archivos:
        try:
            tamano = archivo.stat().st_size
            if tamano > _MAX_BYTES_ARCHIVO_BUSQUEDA:
                omitidos += 1
                continue
            if bytes_leidos + tamano > _MAX_BYTES_TOTALES_BUSQUEDA:
                truncado = True
                break
            with archivo.open("rb") as entrada:
                datos = entrada.read(_MAX_BYTES_ARCHIVO_BUSQUEDA + 1)
        except OSError as fallo:
            logger.exception("No se pudo leer un archivo durante la búsqueda regex.")
            raise ErrorSkill("No se pudo leer un archivo del workspace.", 503) from fallo
        bytes_leidos += len(datos)
        if len(datos) > _MAX_BYTES_ARCHIVO_BUSQUEDA or b"\x00" in datos:
            omitidos += 1
            continue
        try:
            texto = datos.decode("utf-8")
        except UnicodeDecodeError:
            omitidos += 1
            continue
        revisados += 1
        for numero, linea in enumerate(texto.splitlines(), 1):
            restante = fecha_limite - time.monotonic()
            if restante <= 0:
                tiempo_agotado = True
                truncado = True
                break
            try:
                coincidencia = compilada.search(linea, timeout=restante)
            except TimeoutError:
                tiempo_agotado = True
                truncado = True
                break
            if coincidencia is None:
                continue
            if len(resultados) == limite:
                truncado = True
                mas_resultados = True
                break
            fragmento = _fragmento_busqueda(linea, coincidencia.start())
            resultados.append({
                "ruta": archivo.relative_to(raiz).as_posix(),
                "linea": numero,
                "texto": fragmento,
            })
        if tiempo_agotado or mas_resultados:
            break
    return {
        "expresion": expresion,
        "resultados": resultados,
        "archivos_revisados": revisados,
        "archivos_omitidos": omitidos,
        "truncado": truncado,
        "tiempo_agotado": tiempo_agotado,
    }


def preparar(identificadores):
    """Devuelve instrucciones y esquemas de herramientas de skills habilitadas."""
    if not identificadores:
        return "", []
    catalogo = _cargar_catalogo()
    activas = []
    for identificador in identificadores:
        skill = catalogo.get(identificador)
        if skill is None:
            raise ErrorSkill(f"No existe la skill '{identificador}'.", 404)
        if not skill["habilitada"]:
            raise ErrorSkill(f"La skill '{identificador}' está deshabilitada.", 403)
        activas.append(skill)
    nombres = []
    for skill in activas:
        nombres.extend(skill["herramientas"])
    herramientas = [_HERRAMIENTAS[nombre] for nombre in dict.fromkeys(nombres)]
    instrucciones = "\n\n".join(
        f"Skill {skill['nombre']}: {skill['instrucciones']}" for skill in activas
    )
    return instrucciones, herramientas


async def ejecutar(identificador, herramienta, argumentos, agente, workspace_id=None):
    """Ejecuta solo herramientas declaradas por una skill habilitada."""
    skill = _cargar_catalogo().get(identificador)
    if skill is None:
        raise ErrorSkill("No existe la skill.", 404)
    if not skill["habilitada"]:
        raise ErrorSkill("La skill está deshabilitada.", 403)
    if herramienta not in skill["herramientas"]:
        raise ErrorSkill("La herramienta no está permitida por esta skill.", 403)
    if not isinstance(argumentos, dict):
        raise ErrorSkill("arguments debe ser un objeto.")
    if herramienta in _HERRAMIENTAS_ARCHIVOS and not config.API_KEY:
        raise ErrorSkill("Configure API_KEY para usar las herramientas de archivos.", 403)
    try:
        if herramienta == "archivos_listar":
            return _listar_archivos(argumentos, workspace_id)
        if herramienta == "archivos_leer":
            return _leer_archivo(argumentos, workspace_id)
        if herramienta == "archivos_glob":
            return _archivos_glob(argumentos, workspace_id)
        if herramienta == "archivos_buscar":
            return _buscar_texto(argumentos, workspace_id)
        if herramienta == "archivos_grep":
            return _archivos_grep(argumentos, workspace_id)
        if herramienta == "web_fetch":
            return await _web_fetch(argumentos, skill["dominios_permitidos"])
        if herramienta == "web_search":
            return await _web_search(argumentos, skill["searxng_url"])
        if herramienta == "memoria_buscar":
            if set(argumentos) - {"consulta", "tipo", "limite"}:
                raise ErrorSkill("Argumentos inválidos para memoria_buscar.")
            consulta = argumentos.get("consulta")
            tipo = argumentos.get("tipo")
            limite = argumentos.get("limite", 10)
            if (
                not isinstance(consulta, str) or not consulta.strip() or len(consulta) > 500
                or tipo is not None and tipo not in ("corto", "largo")
                or type(limite) is not int or not 1 <= limite <= 50
            ):
                raise ErrorSkill("Argumentos inválidos para memoria_buscar.")
            return await memoria.ejecutar("buscar", agente, consulta, tipo, limite)
        if herramienta == "memoria_guardar":
            if set(argumentos) - {"contenido", "tipo", "metadatos"}:
                raise ErrorSkill("Argumentos inválidos para memoria_guardar.")
            contenido = argumentos.get("contenido")
            tipo = argumentos.get("tipo", "largo")
            metadatos = argumentos.get("metadatos", {})
            if (
                not isinstance(contenido, str) or not contenido.strip() or len(contenido) > 20000
                or tipo not in ("corto", "largo") or not isinstance(metadatos, dict)
            ):
                raise ErrorSkill("Argumentos inválidos para memoria_guardar.")
            try:
                json.dumps(metadatos, allow_nan=False)
            except (TypeError, ValueError) as fallo:
                raise ErrorSkill("metadatos debe contener valores JSON finitos.") from fallo
            return await memoria.ejecutar("guardar", agente, contenido.strip(), tipo, metadatos)
    except memoria.ErrorMemoria as fallo:
        raise ErrorSkill(str(fallo), 503) from fallo
    raise ErrorSkill("La herramienta no tiene implementación.", 501)

