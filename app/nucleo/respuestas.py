# app/nucleo/respuestas.py
"""Envío de respuestas HTTP sobre el protocolo ASGI: JSON completo o flujo SSE.

ASGI exige enviar primero un mensaje `http.response.start` (estado y cabeceras)
y después uno o más `http.response.body`. Una vez enviadas las cabeceras ya no
se puede cambiar el estado HTTP, por eso los errores previos al envío deben
resolverse antes de devolver una `RespuestaStreaming`.
"""
import asyncio
import json
from contextlib import aclosing, suppress
from dataclasses import dataclass, field
from typing import AsyncGenerator, Awaitable, Callable


async def enviar_json(send, estado, datos, cabeceras=()):
    """Envía una respuesta JSON completa con su longitud en bytes."""
    cuerpo = json.dumps(datos, ensure_ascii=False).encode("utf-8")
    await send({
        "type": "http.response.start", "status": estado,
        "headers": [
            (b"content-type", b"application/json; charset=utf-8"),
            (b"content-length", str(len(cuerpo)).encode()),
            *cabeceras,
        ],
    })
    await send({"type": "http.response.body", "body": cuerpo})


@dataclass
class RespuestaStreaming:
    """Respuesta SSE (Server-Sent Events) que una ruta devuelve en lugar de `(estado, datos)`.

    - `eventos`: generador asíncrono que entrega bytes ya formateados como SSE.
    - `estado` y `cabeceras`: cabeceras HTTP de la respuesta.
    - `finalizar`: se ejecuta siempre al terminar el envío (fin normal, error o
      desconexión del cliente). Sirve para liberar recursos, por ejemplo la
      reserva del motor. Debe poder llamarse aunque el flujo nunca se leyera.
    """

    eventos: AsyncGenerator[bytes, None]
    estado: int = 200
    cabeceras: tuple[tuple[bytes, bytes], ...] = field(default_factory=tuple)
    finalizar: Callable[[], Awaitable[None]] | None = None


async def enviar_streaming(receive, send, respuesta: RespuestaStreaming):
    """Transmite SSE sin acumular; los errores HTTP deben resolverse antes de llamarla."""

    async def esperar_desconexion():
        # El servidor avisa por `receive` cuando el cliente cierra la conexión.
        while True:
            mensaje = await receive()
            if mensaje["type"] == "http.disconnect":
                return

    try:
        await _enviar_eventos(send, respuesta, esperar_desconexion)
    finally:
        if respuesta.finalizar is not None:
            await respuesta.finalizar()


async def _enviar_eventos(send, respuesta, esperar_desconexion):
    """Reenvía cada evento apenas llega y corta si el cliente se desconecta.

    Compite en cada vuelta dos tareas: pedir el siguiente evento al generador y
    esperar la desconexión. Así una generación lenta o detenida no deja la
    conexión colgada cuando el cliente ya se fue.
    """
    # aclosing garantiza cerrar el generador (y con él la conexión a llama-server).
    async with aclosing(respuesta.eventos):
        await send({
            "type": "http.response.start",
            "status": respuesta.estado,
            "headers": [
                (b"content-type", b"text/event-stream; charset=utf-8"),
                (b"cache-control", b"no-cache"),
                *respuesta.cabeceras,
            ],
        })
        desconexion = asyncio.create_task(esperar_desconexion())
        siguiente = None
        try:
            while True:
                siguiente = asyncio.create_task(anext(respuesta.eventos))
                terminadas, _ = await asyncio.wait(
                    (siguiente, desconexion), return_when=asyncio.FIRST_COMPLETED
                )
                if desconexion in terminadas:
                    # Propaga errores de receive y cancela la lectura pendiente.
                    desconexion.result()
                    if siguiente.done():
                        try:
                            siguiente.result()
                        except StopAsyncIteration:
                            pass
                    return
                try:
                    evento = siguiente.result()
                except StopAsyncIteration:
                    break
                await send({
                    "type": "http.response.body",
                    "body": evento,
                    "more_body": True,
                })
            # Cuerpo vacío con more_body=False: cierra la respuesta.
            await send({"type": "http.response.body", "body": b"", "more_body": False})
        finally:
            # Evita dejar tareas colgadas si se salió por error o desconexión.
            for tarea in (siguiente, desconexion):
                if tarea is not None and not tarea.done():
                    tarea.cancel()
                    with suppress(asyncio.CancelledError):
                        await tarea