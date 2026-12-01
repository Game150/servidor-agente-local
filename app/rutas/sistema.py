# app/rutas/sistema.py
"""Rutas de estado y control del servidor y del motor de inferencia.

    GET  /system/status      estado general, recursos, agentes y motor
    GET  /system/resources   métricas de CPU, RAM y GPU disponibles
    GET  /engine/status      estado del proceso llama-server
    POST /engine/stop        detiene el motor (espera a las respuestas activas)
"""
from app.nucleo.enrutador import Enrutador
from app.nucleo.errores import respuesta_error
from app.servicios import sistema

router = Enrutador()


@router.get("/system/status")
async def estado(solicitud):
    """Estado general, incluyendo recursos, agentes configurados y motor."""
    try:
        return 200, await sistema.estado_general()
    except sistema.ErrorSistema as fallo:
        return respuesta_error(fallo.estado, str(fallo))


@router.get("/system/resources")
async def recursos(solicitud):
    """Consulta CPU, RAM y telemetría GPU disponible sin iniciar el motor."""
    try:
        return 200, await sistema.recursos_sistema()
    except sistema.ErrorSistema as fallo:
        return respuesta_error(fallo.estado, str(fallo))


@router.get("/engine/status")
async def estado_motor(solicitud):
    """Estado del proceso propio de llama-server; no lo inicia ni lo consulta por red."""
    return 200, sistema.estado_motor()


@router.post("/engine/stop")
async def detener_motor(solicitud):
    """Libera la memoria del modelo; la siguiente solicitud de chat lo vuelve a cargar."""
    return 200, await sistema.detener_motor()