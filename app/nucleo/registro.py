# app/nucleo/registro.py
"""Logging de la aplicación: mensajes con hora y un id corto por solicitud.

Todos los módulos usan el mismo `logger`. El id y la hora de inicio viajan en
ContextVar, por lo que se propagan a las tareas que se crean durante la
solicitud (por ejemplo, la lectura del flujo SSE) sin pasarlos como argumentos.
"""
import logging
import secrets
import sys
import time
from contextvars import ContextVar

logger = logging.getLogger("servidor")

solicitud_id: ContextVar[str] = ContextVar("solicitud_id", default="")
solicitud_inicio: ContextVar[float | None] = ContextVar("solicitud_inicio", default=None)


class FiltroSolicitud(logging.Filter):
    """Agrega `solicitud` a cada registro: '[id] ' dentro de una solicitud, vacío fuera."""

    def filter(self, record: logging.LogRecord) -> bool:
        identificador = solicitud_id.get()
        record.solicitud = f"[{identificador}] " if identificador else ""
        return True


class ManejadorConsola(logging.StreamHandler):
    """Distingue nuestro handler de los que pueda agregar otro componente."""


def configurar_logging() -> None:
    """Agrega el handler de consola una sola vez; se llama al iniciar el servidor."""
    if any(isinstance(manejador, ManejadorConsola) for manejador in logger.handlers):
        return
    manejador = ManejadorConsola(sys.stderr)
    manejador.addFilter(FiltroSolicitud())
    manejador.setFormatter(
        logging.Formatter("%(asctime)s  %(solicitud)s%(message)s", datefmt="%H:%M:%S")
    )
    logger.addHandler(manejador)
    logger.setLevel(logging.INFO)
    logger.propagate = False


def iniciar_solicitud() -> None:
    """Asigna un id nuevo y marca el inicio para medir la duración."""
    solicitud_id.set(secrets.token_hex(2))
    solicitud_inicio.set(time.monotonic())


def segundos_transcurridos() -> float | None:
    inicio = solicitud_inicio.get()
    return None if inicio is None else time.monotonic() - inicio
