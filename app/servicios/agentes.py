# app/servicios/agentes.py
"""Acceso al catálogo de agentes configurados.

Las rutas y los demás servicios usan estas funciones en lugar de leer la
configuración directamente, para tener un único punto de entrada y un único
tipo de error (`ErrorCatalogo`).
"""
from app.nucleo.registro import logger
from app.servicios.configuracion_chat import Agente, ConfiguracionChat, cargar_configuracion


class ErrorCatalogo(Exception):
    """La configuración del catálogo no está disponible o es inválida."""


def cargar_catalogo() -> ConfiguracionChat:
    """Valida la configuración sin iniciar llama-server ni consultar los archivos GGUF.

    El detalle del problema se escribe en el log; la excepción solo lleva un
    mensaje genérico para no exponer rutas internas al cliente.
    """
    try:
        return cargar_configuracion()
    except (OSError, ValueError) as fallo:
        logger.error("No se pudo cargar la configuración de chat: %s", fallo)
        raise ErrorCatalogo("No se pudo cargar la configuración de chat.") from fallo


def buscar_agente(catalogo: ConfiguracionChat, identificador: str) -> Agente | None:
    """Devuelve el agente con ese id, o None si no existe."""
    return next((agente for agente in catalogo.agentes if agente.id == identificador), None)
