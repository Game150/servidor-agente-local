"""Rutas de sesiones explícitas del agente."""
from app.nucleo import config
from app.nucleo.enrutador import Enrutador
from app.nucleo.errores import respuesta_error
from app.servicios import chat, sesiones

router = Enrutador()


def _autorizacion():
    if not config.API_KEY:
        return respuesta_error(403, "Configure API_KEY para usar sesiones persistentes.")
    return None


@router.post("/agent/sessions")
async def crear(solicitud):
    if error := _autorizacion():
        return error
    cuerpo = await solicitud.json()
    if not isinstance(cuerpo, dict) or set(cuerpo) - {"agente", "skills", "workspace_id", "modo"}:
        return respuesta_error(400, "La sesión admite agente, skills, workspace_id y modo.")
    agente = cuerpo.get("agente")
    skills = cuerpo.get("skills")
    workspace = cuerpo.get("workspace_id")
    if not isinstance(agente, str) or not agente.strip() or len(agente) > 100:
        return respuesta_error(400, "agente debe ser texto de hasta 100 caracteres.")
    if skills is not None and (
        not isinstance(skills, list)
        or any(not isinstance(item, str) or not item or len(item) > 100 for item in skills)
        or len(set(skills)) != len(skills)
    ):
        return respuesta_error(400, "skills debe ser una lista de ids distintos.")
    modo = cuerpo.get("modo")
    if modo is not None and modo not in ("agente", "planificacion"):
        return respuesta_error(400, "modo debe ser agente o planificacion.")
    if workspace is not None and (
        not isinstance(workspace, str) or not workspace.strip() or len(workspace) > 100
    ):
        return respuesta_error(400, "workspace_id debe ser un id no vacío.")
    try:
        datos = {
            "agente": agente.strip(), "skills": skills, "workspace_id": workspace,
            "mensajes": [], "plan": [], "pregunta": None, "aprobacion": None,
        }
        if modo is not None:
            datos["modo"] = modo
        sesion = await sesiones.ejecutar("crear", datos)
    except sesiones.ErrorSesion as fallo:
        return respuesta_error(fallo.estado, str(fallo))
    return 201, sesion


@router.get("/agent/sessions")
async def listar(solicitud):
    if error := _autorizacion():
        return error
    try:
        return 200, {"sesiones": await sesiones.ejecutar("listar")}
    except sesiones.ErrorSesion as fallo:
        return respuesta_error(fallo.estado, str(fallo))


@router.get("/agent/sessions/{id}")
async def obtener(solicitud):
    if error := _autorizacion():
        return error
    try:
        sesion = await sesiones.ejecutar("obtener", solicitud.parametros["id"])
    except sesiones.ErrorSesion as fallo:
        return respuesta_error(fallo.estado, str(fallo))
    return (200, sesion) if sesion else respuesta_error(404, "No existe la sesión.")


@router.post("/agent/sessions/{id}/turn")
async def continuar(solicitud):
    if error := _autorizacion():
        return error
    cuerpo = await solicitud.json()
    texto = cuerpo.get("mensaje") if isinstance(cuerpo, dict) else None
    if (
        not isinstance(cuerpo, dict) or set(cuerpo) != {"mensaje"}
        or not isinstance(texto, str) or not texto.strip() or len(texto) > 20000
    ):
        return respuesta_error(400, "mensaje debe ser texto de entre 1 y 20000 caracteres.")
    try:
        return 200, await sesiones.continuar(solicitud.parametros["id"], texto)
    except sesiones.ErrorSesion as fallo:
        return respuesta_error(fallo.estado, str(fallo))
    except chat.ErrorChat as fallo:
        return fallo.estado, fallo.datos


@router.post("/agent/sessions/{id}/approval")
async def aprobar(solicitud):
    if error := _autorizacion():
        return error
    cuerpo = await solicitud.json()
    if (
        not isinstance(cuerpo, dict) or set(cuerpo) != {"id", "aprobada"}
        or not isinstance(cuerpo["id"], str) or not cuerpo["id"]
        or type(cuerpo["aprobada"]) is not bool
    ):
        return respuesta_error(400, "Se requiere el id de la propuesta y aprobada booleano.")
    try:
        return 200, await sesiones.decidir_cambio(
            solicitud.parametros["id"], cuerpo["id"], cuerpo["aprobada"],
        )
    except sesiones.ErrorSesion as fallo:
        return respuesta_error(fallo.estado, str(fallo))
    except chat.ErrorChat as fallo:
        return fallo.estado, fallo.datos


@router.delete("/agent/sessions/{id}")
async def eliminar(solicitud):
    if error := _autorizacion():
        return error
    try:
        eliminado = await sesiones.ejecutar("eliminar", solicitud.parametros["id"])
    except sesiones.ErrorSesion as fallo:
        return respuesta_error(fallo.estado, str(fallo))
    if not eliminado:
        return respuesta_error(404, "No existe la sesión.")
    return 200, {"eliminado": True}
