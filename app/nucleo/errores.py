# app/nucleo/errores.py
"""Errores en el formato de la API de OpenAI: {"error": {"message", "type", "code"}}.

Los clientes compatibles con OpenAI esperan este formato, tanto en la respuesta
HTTP como dentro de un flujo SSE. Todas las rutas y servicios deben usarlo.
"""
import json


def tipo_error(estado: int) -> str:
    """Clasifica un estado HTTP en el `type` que usa OpenAI."""
    if estado in (401, 403):
        return "authentication_error"
    if estado == 404:
        return "not_found_error"
    if estado < 500:
        return "invalid_request_error"
    return "server_error"


def cuerpo_error(estado: int, mensaje: str) -> dict:
    """Cuerpo JSON de un error; sirve para respuestas HTTP y para eventos SSE."""
    return {"error": {"message": mensaje, "type": tipo_error(estado), "code": estado}}


def respuesta_error(estado: int, mensaje: str) -> tuple[int, dict]:
    """Respuesta lista para devolver desde una ruta."""
    return estado, cuerpo_error(estado, mensaje)


def pendiente(funcionalidad: str) -> tuple[int, dict]:
    """501 para rutas registradas cuya funcionalidad todavía no existe."""
    return respuesta_error(501, f"{funcionalidad}: pendiente.")


def evento_sse_error(estado: int, mensaje: str) -> bytes:
    """Error dentro de un flujo SSE ya iniciado, donde no se puede cambiar el estado HTTP."""
    cuerpo = json.dumps(cuerpo_error(estado, mensaje), ensure_ascii=False)
    return f"data: {cuerpo}\n\n".encode("utf-8")
