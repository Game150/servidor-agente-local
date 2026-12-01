"""Servicio de continuaciones de texto compatible con OpenAI."""
import json
from typing import AsyncGenerator

import httpx

from app.nucleo.errores import cuerpo_error, evento_sse_error
from app.nucleo.registro import logger
from app.servicios.agentes import ErrorCatalogo, buscar_agente, cargar_catalogo
from app.servicios.chat import ErrorChat, FlujoChat, _error
from app.servicios.metricas_chat import MetricasChat
from app.servicios.motor_chat import ErrorMotor, motor


async def completar_texto(
    identificador: str, prompt: str | list[str], stream: bool,
    max_tokens: int | None = None, parametros_cliente: dict | None = None,
    opciones_stream: dict | None = None,
):
    """Envía un prompt al endpoint `/v1/completions` de llama-server."""
    try:
        catalogo = cargar_catalogo()
    except ErrorCatalogo as fallo:
        raise _error(503, "No se pudo cargar la configuración de chat.") from fallo
    agente = buscar_agente(catalogo, identificador)
    if agente is None:
        raise _error(404, "No existe el agente.")

    payload = {
        **agente.parametros, "model": "local", "prompt": prompt, "stream": stream,
    }
    if not agente.forzar_parametros:
        payload.update(parametros_cliente or {})
    if max_tokens is not None:
        limite_agente = agente.parametros.get("max_tokens")
        payload["max_tokens"] = min(max_tokens, limite_agente) if limite_agente is not None else max_tokens
    if stream:
        payload["stream_options"] = (
            opciones_stream if opciones_stream is not None else {"include_usage": True}
        )

    reservada = False
    respuesta = None
    transferida = False
    metricas = MetricasChat()
    try:
        await motor.reservar(catalogo, agente)
        reservada = True
        respuesta = await motor.enviar(catalogo, payload, endpoint="completions")
        if respuesta.status_code >= 400:
            contenido = await respuesta.aread()
            try:
                datos = json.loads(contenido)
            except (json.JSONDecodeError, UnicodeDecodeError) as fallo:
                raise _error(respuesta.status_code, "llama-server devolvió un error.") from fallo
            if isinstance(datos, dict) and isinstance(datos.get("error"), dict):
                raise ErrorChat(respuesta.status_code, datos)
            raise _error(respuesta.status_code, "llama-server devolvió un error.")

        if stream:
            if "text/event-stream" not in respuesta.headers.get("content-type", "").lower():
                raise _error(502, "llama-server no devolvió un flujo SSE.")

            async def eventos() -> AsyncGenerator[bytes, None]:
                try:
                    async for fragmento in respuesta.aiter_bytes():
                        metricas.observar(fragmento)
                        yield fragmento
                except httpx.TimeoutException:
                    logger.error("llama-server no envió datos dentro del tiempo de inactividad.")
                    yield evento_sse_error(504, "llama-server excedió el tiempo de espera.")
                    yield b"data: [DONE]\n\n"
                except httpx.HTTPError as fallo:
                    logger.error("Se interrumpió el flujo de llama-server: %s", fallo)
                    yield evento_sse_error(503, "Se interrumpió la conexión con llama-server.")
                    yield b"data: [DONE]\n\n"

            async def finalizar():
                try:
                    metricas.terminar()
                    metricas.registrar(agente.id)
                    await respuesta.aclose()
                finally:
                    await motor.liberar()

            transferida = True
            return FlujoChat(eventos(), finalizar, respuesta.status_code)

        contenido = await respuesta.aread()
        try:
            datos = json.loads(contenido)
        except (json.JSONDecodeError, UnicodeDecodeError) as fallo:
            raise _error(502, "llama-server devolvió una respuesta JSON inválida.") from fallo
        if not isinstance(datos, dict) or not isinstance(datos.get("choices"), list):
            raise _error(502, "llama-server devolvió una respuesta de completions inválida.")
        metricas.actualizar(datos)
        metricas.registrar(agente.id)
        return respuesta.status_code, datos
    except ErrorMotor as fallo:
        raise _error(fallo.estado, str(fallo)) from fallo
    except httpx.TimeoutException as fallo:
        raise _error(504, "llama-server excedió el tiempo de espera.") from fallo
    except httpx.RequestError as fallo:
        raise _error(503, "No se pudo comunicar con llama-server.") from fallo
    finally:
        if not transferida and reservada:
            try:
                if respuesta is not None:
                    await respuesta.aclose()
            finally:
                await motor.liberar()
