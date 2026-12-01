"""Catálogo de skills y ejecución de un conjunto reducido de herramientas seguras."""
import json
import re
import sqlite3
from contextlib import closing

import yaml

from app.nucleo import config
from app.nucleo.registro import logger
from app.servicios import memoria


class ErrorSkill(Exception):
    """Error de catálogo, autorización o ejecución de una skill."""

    def __init__(self, mensaje: str, estado: int = 400):
        super().__init__(mensaje)
        self.estado = estado


_ID = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_HERRAMIENTAS = {
    "memoria_buscar": {
        "type": "function",
        "function": {
            "name": "memoria_buscar",
            "description": "Busca recuerdos textuales del agente.",
            "parameters": {
                "type": "object",
                "properties": {
                    "consulta": {"type": "string"},
                    "tipo": {"type": "string", "enum": ["corto", "largo"]},
                    "limite": {"type": "integer"},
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
                    "contenido": {"type": "string"},
                    "tipo": {"type": "string", "enum": ["corto", "largo"]},
                    "metadatos": {"type": "object"},
                },
                "required": ["contenido"],
                "additionalProperties": False,
            },
        },
    },
}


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
            }:
                raise ValueError(f"{archivo.name}: campos de skill inválidos.")
            identificador = datos.get("id")
            herramientas = datos.get("herramientas", [])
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
            ):
                raise ValueError(f"{archivo.name}: configuración de skill inválida.")
            catalogo[identificador] = {
                **datos,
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


async def ejecutar(identificador, herramienta, argumentos, agente):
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
    try:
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

