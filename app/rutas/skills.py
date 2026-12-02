# app/rutas/skills.py
"""Rutas para consultar, habilitar y ejecutar skills declarativas."""
from app.nucleo.enrutador import Enrutador
from app.nucleo.errores import respuesta_error
from app.servicios import skills as servicio

router = Enrutador()


@router.get("/agent/workspaces")
async def listar_workspaces(solicitud):
    try:
        return 200, {"workspaces": servicio.listar_workspaces()}
    except servicio.ErrorSkill as fallo:
        return _fallo(fallo)


def _fallo(fallo):
    return respuesta_error(fallo.estado, str(fallo))


@router.get("/agent/skills")
async def listar_skills(solicitud):
    try:
        return 200, {"skills": servicio.listar()}
    except servicio.ErrorSkill as fallo:
        return _fallo(fallo)


@router.get("/agent/skills/{id}")
async def obtener_skill(solicitud):
    try:
        skill = servicio.obtener(solicitud.parametros["id"])
    except servicio.ErrorSkill as fallo:
        return _fallo(fallo)
    if skill is None:
        return respuesta_error(404, "No existe la skill.")
    return 200, skill


@router.patch("/agent/skills/{id}")
async def configurar_skill(solicitud):
    cuerpo = await solicitud.json()
    if not isinstance(cuerpo, dict) or set(cuerpo) != {"habilitada"} or not isinstance(
        cuerpo["habilitada"], bool,
    ):
        return respuesta_error(400, "El cuerpo debe contener habilitada como booleano.")
    try:
        return 200, servicio.configurar(solicitud.parametros["id"], cuerpo["habilitada"])
    except servicio.ErrorSkill as fallo:
        return _fallo(fallo)


@router.post("/agent/skills/execute")
async def ejecutar_skill(solicitud):
    cuerpo = await solicitud.json()
    if (
        not isinstance(cuerpo, dict)
        or set(cuerpo) - {"skill", "herramienta", "argumentos", "agente", "workspace_id"}
        or not isinstance(cuerpo.get("skill"), str)
        or not isinstance(cuerpo.get("herramienta"), str)
        or not isinstance(cuerpo.get("argumentos", {}), dict)
        or "workspace_id" in cuerpo and (
            not isinstance(cuerpo["workspace_id"], str) or not cuerpo["workspace_id"].strip()
        )
    ):
        return respuesta_error(400, "Se requiere skill, herramienta y argumentos como objeto.")
    agente = cuerpo.get("agente", "default")
    if not isinstance(agente, str) or not agente.strip():
        return respuesta_error(400, "agente debe ser texto no vacío.")
    try:
        resultado = await servicio.ejecutar(
            cuerpo["skill"], cuerpo["herramienta"], cuerpo.get("argumentos", {}), agente,
            workspace_id=cuerpo.get("workspace_id"),
        )
    except servicio.ErrorSkill as fallo:
        return _fallo(fallo)
    return 200, {"resultado": resultado}