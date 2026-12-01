# app/rutas/mcp.py
"""Administración de servidores y capacidades MCP configurados localmente."""
from app.nucleo import config
from app.nucleo.enrutador import Enrutador
from app.nucleo.errores import respuesta_error
from app.servicios import mcp as servicio

router = Enrutador()


def _fallo(fallo):
    return respuesta_error(fallo.estado, str(fallo))


def _requiere_clave():
    if not config.API_KEY:
        return respuesta_error(503, "Configure API_KEY para administrar servidores MCP.")
    return None


@router.get("/agent/mcp")
async def servidores_mcp(solicitud):
    error = _requiere_clave()
    if error is not None:
        return error
    try:
        return 200, {"servidores": await servicio.gestor.listar()}
    except servicio.ErrorMCP as fallo:
        return _fallo(fallo)


@router.post("/agent/mcp")
async def conectar(solicitud):
    error = _requiere_clave()
    if error is not None:
        return error
    cuerpo = await solicitud.json()
    if not isinstance(cuerpo, dict) or set(cuerpo) != {"id"}:
        return respuesta_error(400, "El cuerpo debe contener solo el id de un servidor registrado.")
    if not isinstance(cuerpo["id"], str) or not cuerpo["id"].strip():
        return respuesta_error(400, "id debe ser texto no vacío.")
    try:
        return 200, await servicio.gestor.conectar(cuerpo["id"])
    except servicio.ErrorMCP as fallo:
        return _fallo(fallo)


@router.post("/agent/mcp/{id}/disconnect")
async def desconectar(solicitud):
    error = _requiere_clave()
    if error is not None:
        return error
    try:
        return 200, await servicio.gestor.desconectar(solicitud.parametros["id"])
    except servicio.ErrorMCP as fallo:
        return _fallo(fallo)


@router.get("/agent/mcp/{id}/tools")
async def herramientas(solicitud):
    error = _requiere_clave()
    if error is not None:
        return error
    try:
        return 200, {"tools": await servicio.gestor.herramientas(solicitud.parametros["id"])}
    except servicio.ErrorMCP as fallo:
        return _fallo(fallo)


@router.get("/agent/mcp/{id}/resources")
async def recursos(solicitud):
    error = _requiere_clave()
    if error is not None:
        return error
    try:
        return 200, {"resources": await servicio.gestor.recursos(solicitud.parametros["id"])}
    except servicio.ErrorMCP as fallo:
        return _fallo(fallo)


@router.get("/agent/mcp/{id}/prompts")
async def prompts(solicitud):
    error = _requiere_clave()
    if error is not None:
        return error
    try:
        return 200, {"prompts": await servicio.gestor.prompts(solicitud.parametros["id"])}
    except servicio.ErrorMCP as fallo:
        return _fallo(fallo)


@router.post("/agent/mcp/{id}/tools/call")
async def ejecutar_herramienta(solicitud):
    error = _requiere_clave()
    if error is not None:
        return error
    cuerpo = await solicitud.json()
    if (
        not isinstance(cuerpo, dict) or set(cuerpo) - {"name", "arguments"}
        or not isinstance(cuerpo.get("name"), str) or not cuerpo["name"]
        or not isinstance(cuerpo.get("arguments", {}), dict)
    ):
        return respuesta_error(400, "Se requiere name y arguments debe ser un objeto.")
    try:
        resultado = await servicio.gestor.ejecutar_herramienta(
            solicitud.parametros["id"], cuerpo["name"], cuerpo.get("arguments", {}),
        )
        return 200, resultado
    except servicio.ErrorMCP as fallo:
        return _fallo(fallo)


@router.post("/agent/mcp/{id}/resources/read")
async def leer_recurso(solicitud):
    error = _requiere_clave()
    if error is not None:
        return error
    cuerpo = await solicitud.json()
    if (
        not isinstance(cuerpo, dict) or set(cuerpo) != {"uri"}
        or not isinstance(cuerpo.get("uri"), str)
    ):
        return respuesta_error(400, "uri debe ser texto.")
    try:
        return 200, await servicio.gestor.leer_recurso(
            solicitud.parametros["id"], cuerpo["uri"],
        )
    except servicio.ErrorMCP as fallo:
        return _fallo(fallo)


@router.post("/agent/mcp/{id}/prompts/get")
async def obtener_prompt(solicitud):
    error = _requiere_clave()
    if error is not None:
        return error
    cuerpo = await solicitud.json()
    if (
        not isinstance(cuerpo, dict) or set(cuerpo) - {"name", "arguments"}
        or not isinstance(cuerpo.get("name"), str)
        or not isinstance(cuerpo.get("arguments", {}), dict)
    ):
        return respuesta_error(400, "Se requiere name y arguments debe ser un objeto.")
    try:
        return 200, await servicio.gestor.obtener_prompt(
            solicitud.parametros["id"], cuerpo["name"], cuerpo.get("arguments", {}),
        )
    except servicio.ErrorMCP as fallo:
        return _fallo(fallo)