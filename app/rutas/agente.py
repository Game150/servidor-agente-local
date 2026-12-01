# app/rutas/agente.py
"""Rutas de agentes: consulta de los configurados y precarga del modelo.

    GET  /agents              lista de agentes
    GET  /agents/{id}         un agente
    POST /agents/{id}/start   carga el modelo del agente sin generar nada
"""
from app.nucleo.enrutador import Enrutador
from app.nucleo.errores import respuesta_error
from app.servicios import agentes as catalogo
from app.servicios import sistema

router = Enrutador()


def _agente(agente):
    """Datos públicos de un agente; la ruta del modelo se reduce al nombre del archivo."""
    datos = {
        "id": agente.id,
        "modelo": agente.modelo.name,
        "parametros": agente.parametros,
        "skills": list(agente.skills),
        "forzar_parametros": agente.forzar_parametros,
    }
    if agente.perfil_prompt is not None:
        datos["perfil_prompt"] = agente.perfil_prompt
    if agente.nombre is not None:
        datos["nombre"] = agente.nombre
    if agente.descripcion is not None:
        datos["descripcion"] = agente.descripcion
    return datos


@router.get("/agents")
async def agentes(solicitud):
    """Lista los agentes definidos en los YAML de AGENTES_DIR."""
    try:
        configuracion = catalogo.cargar_catalogo()
    except catalogo.ErrorCatalogo as fallo:
        return respuesta_error(503, str(fallo))
    datos = [_agente(agente) for agente in configuracion.agentes]
    return 200, {"total": len(datos), "agentes": datos}


@router.get("/agents/{id}")
async def un_agente(solicitud):
    """Devuelve un agente por id, o 404 si no existe."""
    try:
        configuracion = catalogo.cargar_catalogo()
    except catalogo.ErrorCatalogo as fallo:
        return respuesta_error(503, str(fallo))
    agente = catalogo.buscar_agente(configuracion, solicitud.parametros["id"])
    if agente is None:
        return respuesta_error(404, "No existe el agente.")
    return 200, _agente(agente)


@router.post("/agents/{id}/start")
async def iniciar_agente(solicitud):
    """Precarga el modelo del agente para evitar la espera del primer mensaje."""
    try:
        return 200, await sistema.precargar_agente(solicitud.parametros["id"])
    except sistema.ErrorSistema as fallo:
        return respuesta_error(fallo.estado, str(fallo))