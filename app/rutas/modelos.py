# app/rutas/modelos.py
"""Rutas de modelos.

    GET /v1/models        agentes en formato OpenAI (los clientes los ven como "modelos")
    GET /v1/models/{id}   un agente en ese formato
    GET /models           archivos GGUF disponibles en MODELOS_DIR
    GET /models/{id}      información de un GGUF por nombre
    POST /models/download descarga de un GGUF público de Hugging Face

Aviso: el `id` público en /v1/models es el del agente, no el nombre del archivo GGUF.
"""
from app.nucleo.enrutador import Enrutador
from app.nucleo.errores import respuesta_error
from app.nucleo import config
from app.servicios import agentes as catalogo
from app.servicios import modelos

router = Enrutador()


def _modelo(agente):
    """Formato mínimo de modelo de OpenAI."""
    # El id público es el del agente; no se inventa el contexto del modelo.
    return {
        "id": agente.id, "object": "model", "created": 0,
        "owned_by": "servidor-agente-local",
    }


@router.get("/models")
async def listar_gguf(solicitud):
    """Archivos GGUF disponibles; es distinto de /v1/models, que lista agentes."""
    try:
        configuracion = catalogo.cargar_catalogo()
        archivos = await modelos.listar_modelos(configuracion)
    except catalogo.ErrorCatalogo as fallo:
        return respuesta_error(503, str(fallo))
    except modelos.ErrorModelos as fallo:
        return respuesta_error(fallo.estado, str(fallo))
    datos = [
        {"nombre": m.nombre, "ruta": m.ruta, "tamano_bytes": m.tamano_bytes} for m in archivos
    ]
    return 200, {"total": len(datos), "modelos": datos}


@router.post("/models/download")
async def descargar_gguf(solicitud):
    """Descarga un GGUF público de Hugging Face; requiere API_KEY configurada."""
    if not config.API_KEY:
        return respuesta_error(503, "Configure API_KEY para descargar modelos.")
    cuerpo = await solicitud.json()
    if (
        not isinstance(cuerpo, dict)
        or set(cuerpo) - {"repo_id", "filename", "revision"}
        or not isinstance(cuerpo.get("repo_id"), str)
        or not isinstance(cuerpo.get("filename"), str)
        or ("revision" in cuerpo and not isinstance(cuerpo["revision"], str))
    ):
        return respuesta_error(
            400, "Se requiere repo_id y filename; revision es opcional.",
        )
    try:
        modelo = await modelos.descargar_modelo(
            cuerpo["repo_id"], cuerpo["filename"], cuerpo.get("revision", "main"),
        )
    except modelos.ErrorModelos as fallo:
        return respuesta_error(fallo.estado, str(fallo))
    return 201, {
        "nombre": modelo.nombre, "ruta": modelo.ruta,
        "tamano_bytes": modelo.tamano_bytes,
    }


@router.get("/models/{id}")
async def detalle_gguf(solicitud):
    """Devuelve información de un GGUF identificado por su nombre sin extensión."""
    try:
        configuracion = catalogo.cargar_catalogo()
        archivos = await modelos.listar_modelos(configuracion)
    except catalogo.ErrorCatalogo as fallo:
        return respuesta_error(503, str(fallo))
    except modelos.ErrorModelos as fallo:
        return respuesta_error(fallo.estado, str(fallo))
    coincidencias = [
        modelo for modelo in archivos if modelo.nombre == solicitud.parametros["id"]
    ]
    if not coincidencias:
        return respuesta_error(404, "No existe el modelo GGUF.")
    if len(coincidencias) > 1:
        return respuesta_error(409, "Hay varios GGUF con ese nombre; consulta GET /models.")
    modelo = coincidencias[0]
    return 200, {
        "nombre": modelo.nombre, "ruta": modelo.ruta, "tamano_bytes": modelo.tamano_bytes,
    }


@router.get("/v1/models")
async def listar(solicitud):
    """Lista los agentes configurados en formato OpenAI."""
    try:
        configuracion = catalogo.cargar_catalogo()
    except catalogo.ErrorCatalogo as fallo:
        return respuesta_error(503, str(fallo))
    return 200, {"object": "list", "data": [_modelo(a) for a in configuracion.agentes]}


@router.get("/v1/models/{id}")
async def uno(solicitud):
    """Devuelve un agente en formato OpenAI, o 404 si no existe."""
    try:
        configuracion = catalogo.cargar_catalogo()
    except catalogo.ErrorCatalogo as fallo:
        return respuesta_error(503, str(fallo))
    agente = catalogo.buscar_agente(configuracion, solicitud.parametros["id"])
    if agente is None:
        return respuesta_error(404, "No existe el modelo.")
    return 200, _modelo(agente)