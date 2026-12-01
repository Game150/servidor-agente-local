# app/rutas/memoria.py
"""Rutas de memoria: CRUD y búsqueda textual de recuerdos por agente."""
import json
from urllib.parse import parse_qs

from app.nucleo.enrutador import Enrutador
from app.nucleo.errores import respuesta_error
from app.servicios import memoria as servicio

router = Enrutador()


def _validar(agente, contenido, tipo, metadatos):
    if not isinstance(agente, str) or not agente.strip() or len(agente) > 100:
        raise ValueError("agente debe ser texto de hasta 100 caracteres.")
    if not isinstance(contenido, str) or not contenido.strip() or len(contenido) > 20000:
        raise ValueError("contenido debe tener entre 1 y 20000 caracteres.")
    if tipo not in ("corto", "largo"):
        raise ValueError("tipo debe ser corto o largo.")
    if not isinstance(metadatos, dict):
        raise ValueError("metadatos debe ser un objeto.")
    try:
        json.dumps(metadatos, allow_nan=False)
    except (TypeError, ValueError) as fallo:
        raise ValueError("metadatos debe contener valores JSON finitos.") from fallo


def _error_entrada(fallo):
    return respuesta_error(400, str(fallo))


def _error_servicio(fallo):
    return respuesta_error(503, str(fallo))


@router.get("/agent/memory")
async def memoria(solicitud):
    parametros = parse_qs(solicitud.scope.get("query_string", b"").decode("utf-8"))
    agente = parametros.get("agente", ["default"])[0]
    tipo = parametros.get("tipo", [None])[0]
    try:
        if not agente.strip() or len(agente) > 100:
            raise ValueError("agente debe tener de 1 a 100 caracteres.")
        limite = int(parametros.get("limite", ["50"])[0])
        desplazamiento = int(parametros.get("desplazamiento", ["0"])[0])
        if not 1 <= limite <= 100 or desplazamiento < 0:
            raise ValueError("limite debe estar entre 1 y 100 y desplazamiento no puede ser negativo.")
        if tipo is not None and tipo not in ("corto", "largo"):
            raise ValueError("tipo debe ser corto o largo.")
        recuerdos = await servicio.ejecutar("listar", agente, tipo, limite, desplazamiento)
    except (ValueError, UnicodeDecodeError) as fallo:
        return _error_entrada(fallo)
    except servicio.ErrorMemoria as fallo:
        return _error_servicio(fallo)
    return 200, {"recuerdos": recuerdos, "total": len(recuerdos)}


@router.post("/agent/memory")
async def guardar(solicitud):
    cuerpo = await solicitud.json()
    if not isinstance(cuerpo, dict) or set(cuerpo) - {"agente", "contenido", "tipo", "metadatos"}:
        return respuesta_error(400, "La solicitud debe contener solo agente, contenido, tipo y metadatos.")
    agente = cuerpo.get("agente", "default")
    contenido = cuerpo.get("contenido")
    tipo = cuerpo.get("tipo", "largo")
    metadatos = cuerpo.get("metadatos", {})
    try:
        _validar(agente, contenido, tipo, metadatos)
        recuerdo = await servicio.ejecutar("guardar", agente.strip(), contenido.strip(), tipo, metadatos)
    except ValueError as fallo:
        return _error_entrada(fallo)
    except servicio.ErrorMemoria as fallo:
        return _error_servicio(fallo)
    return 201, recuerdo


@router.get("/agent/memory/{id}")
async def obtener(solicitud):
    try:
        identificador = int(solicitud.parametros["id"])
        if identificador < 1:
            raise ValueError("El id debe ser positivo.")
        recuerdo = await servicio.ejecutar("obtener", identificador)
    except ValueError as fallo:
        return _error_entrada(fallo)
    except servicio.ErrorMemoria as fallo:
        return _error_servicio(fallo)
    if recuerdo is None:
        return respuesta_error(404, "No existe el recuerdo.")
    return 200, recuerdo


@router.patch("/agent/memory/{id}")
async def actualizar(solicitud):
    cuerpo = await solicitud.json()
    if not isinstance(cuerpo, dict) or not cuerpo or set(cuerpo) - {"contenido", "tipo", "metadatos"}:
        return respuesta_error(400, "Se requiere un objeto con contenido, tipo o metadatos.")
    try:
        identificador = int(solicitud.parametros["id"])
        if identificador < 1:
            raise ValueError("El id debe ser positivo.")
        actual = await servicio.ejecutar("obtener", identificador)
        if actual is None:
            return respuesta_error(404, "No existe el recuerdo.")
        _validar(
            actual["agente"], cuerpo.get("contenido", actual["contenido"]),
            cuerpo.get("tipo", actual["tipo"]), cuerpo.get("metadatos", actual["metadatos"]),
        )
        recuerdo = await servicio.ejecutar("actualizar", identificador, cuerpo)
    except ValueError as fallo:
        return _error_entrada(fallo)
    except servicio.ErrorMemoria as fallo:
        return _error_servicio(fallo)
    return 200, recuerdo


@router.delete("/agent/memory/{id}")
async def eliminar(solicitud):
    try:
        identificador = int(solicitud.parametros["id"])
        if identificador < 1:
            raise ValueError("El id debe ser positivo.")
        eliminado = await servicio.ejecutar("eliminar", identificador)
    except ValueError as fallo:
        return _error_entrada(fallo)
    except servicio.ErrorMemoria as fallo:
        return _error_servicio(fallo)
    if not eliminado:
        return respuesta_error(404, "No existe el recuerdo.")
    return 200, {"eliminado": True, "id": identificador}


@router.post("/agent/memory/search")
async def buscar_memoria(solicitud):
    cuerpo = await solicitud.json()
    if not isinstance(cuerpo, dict) or set(cuerpo) - {"agente", "consulta", "tipo", "limite"}:
        return respuesta_error(400, "La solicitud contiene campos no admitidos.")
    consulta = cuerpo.get("consulta")
    agente = cuerpo.get("agente", "default")
    tipo = cuerpo.get("tipo")
    limite = cuerpo.get("limite", 10)
    if not isinstance(consulta, str) or not consulta.strip() or len(consulta) > 500:
        return respuesta_error(400, "consulta debe tener entre 1 y 500 caracteres.")
    if not isinstance(agente, str) or not agente.strip() or len(agente) > 100:
        return respuesta_error(400, "agente debe ser texto de hasta 100 caracteres.")
    if tipo is not None and tipo not in ("corto", "largo"):
        return respuesta_error(400, "tipo debe ser corto o largo.")
    if type(limite) is not int or not 1 <= limite <= 50:
        return respuesta_error(400, "limite debe ser un entero entre 1 y 50.")
    try:
        resultados = await servicio.ejecutar(
            "buscar", agente.strip(), consulta.strip(), tipo, limite,
        )
    except servicio.ErrorMemoria as fallo:
        return _error_servicio(fallo)
    return 200, {"resultados": resultados, "total": len(resultados), "busqueda": "textual"}