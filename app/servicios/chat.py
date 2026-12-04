"""Servicio de chat: valida el agente, coordina el motor y procesa sus respuestas."""
import json
from dataclasses import dataclass
from typing import AsyncGenerator, Awaitable, Callable

import httpx

from app.nucleo.errores import cuerpo_error, evento_sse_error
from app.nucleo import config as config_general
from app.nucleo.registro import logger
from app.servicios import skills as servicio_skills
from app.servicios.agentes import ErrorCatalogo, buscar_agente, cargar_catalogo
from app.servicios.metricas_chat import MetricasChat
from app.servicios.motor_chat import ErrorMotor, motor
from app.servicios.prompts import aplicar_prompt_sistema
from app.servicios.compactacion import ErrorCompactacion, ResultadoCompactacion
from app.servicios import compactacion
from app.servicios.validacion_openai import validar_herramientas

MAX_RONDAS = 6


class ErrorChat(Exception):
    """Error con el estado HTTP y el cuerpo exactos que debe recibir el cliente."""

    def __init__(self, estado: int, datos: dict):
        super().__init__(str(datos))
        self.estado = estado
        self.datos = datos


def _error(estado: int, mensaje: str) -> ErrorChat:
    return ErrorChat(estado, cuerpo_error(estado, mensaje))


def _error_de_llama(estado: int, contenido: bytes) -> ErrorChat:
    try:
        datos = json.loads(contenido)
    except (json.JSONDecodeError, UnicodeDecodeError):
        logger.warning("llama-server devolvió un error no JSON: HTTP %s", estado)
    else:
        if isinstance(datos, dict) and isinstance(datos.get("error"), dict):
            return ErrorChat(estado, datos)
        logger.warning("llama-server devolvió un error con formato desconocido.")
    return _error(estado, "llama-server devolvió un error.")


@dataclass
class FlujoChat:
    """Respuesta SSE cuya reserva del motor se libera al terminar el envío."""

    eventos: AsyncGenerator[bytes, None]
    finalizar: Callable[[], Awaitable[None]]
    estado: int


async def completar_chat(
    identificador: str, mensajes: list[dict], stream: bool,
    max_tokens: int | None = None, herramientas: list[dict] | None = None,
    opciones_stream: dict[str, bool] | None = None,
    parametros_cliente: dict | None = None,
    skills_solicitadas: list[str] | None = None,
    compactar_contexto: bool = False,
    workspace_id: str | None = None,
    registrar_herramienta: Callable[[dict], Awaitable[None]] | None = None,
):
    """Genera una conversación y ejecuta solo las herramientas de skills habilitadas.

    El historial de entrada no se muta. Las herramientas del cliente siguen
    devolviéndose para que el cliente pueda ejecutarlas; las tools internas de
    skills se resuelven aquí con un límite de seis rondas.
    """
    try:
        catalogo = cargar_catalogo()
    except ErrorCatalogo as fallo:
        raise _error(503, "No se pudo cargar la configuración de chat.") from fallo
    agente = buscar_agente(catalogo, identificador)
    if agente is None:
        raise _error(404, "No existe el agente.")

    try:
        skills_activas = (
            list(agente.skills) if skills_solicitadas is None else skills_solicitadas
        )
        instrucciones_skill, herramientas_skill = servicio_skills.preparar(skills_activas)
    except servicio_skills.ErrorSkill as fallo:
        raise _error(fallo.estado, str(fallo)) from fallo
    nombres_skill = {item["function"]["name"] for item in herramientas_skill}
    if any(nombre.startswith("archivos_") for nombre in nombres_skill):
        if not config_general.API_KEY:
            raise _error(403, "Configure API_KEY para usar las herramientas de archivos.")
        if workspace_id is None:
            raise _error(400, "workspace_id es obligatorio para las herramientas de archivos.")
        try:
            workspace = servicio_skills.resolver_workspace(workspace_id)
        except servicio_skills.ErrorSkill as fallo:
            raise _error(fallo.estado, str(fallo)) from fallo
        instrucciones_skill += (
            f"\n\nWorkspace activo: {workspace.nombre} (id: {workspace.id}). "
            "Usa rutas relativas al workspace; no intentes usar rutas absolutas."
        )

    historial = aplicar_prompt_sistema(mensajes, {
        "perfil_prompt": agente.perfil_prompt,
        "system_prompt": agente.system_prompt,
    })
    if instrucciones_skill:
        if historial and historial[0].get("role") == "system" and isinstance(
            historial[0].get("content"), str,
        ):
            historial[0]["content"] += "\n\n" + instrucciones_skill
        else:
            historial.insert(0, {"role": "system", "content": instrucciones_skill})

    herramientas_cliente = herramientas if herramientas is not None else []
    problema_herramientas = validar_herramientas(herramientas_cliente)
    if problema_herramientas:
        raise _error(400, problema_herramientas)
    nombres_cliente = {
        herramienta["function"]["name"] for herramienta in herramientas_cliente
    }
    if nombres_cliente.intersection(nombres_skill):
        raise _error(400, "tools contiene nombres reservados por las skills activas.")

    if agente.perfil_prompt == "desarrollo" and not herramientas_cliente and not herramientas_skill:
        historial[0]["content"] += (
            "\n\nEn esta solicitud no hay herramientas disponibles. No tienes acceso a archivos, "
            "directorios, comandos ni búsqueda web; no afirmes haberlos consultado o ejecutado."
        )

    payload = {
        **agente.parametros, "model": "local", "messages": historial, "stream": stream,
    }
    if not agente.forzar_parametros:
        payload.update(parametros_cliente or {})
    if max_tokens is not None:
        limite_agente = agente.parametros.get("max_tokens")
        payload["max_tokens"] = min(max_tokens, limite_agente) if limite_agente is not None else max_tokens
    if herramientas_cliente or herramientas_skill:
        payload["tools"] = [*herramientas_cliente, *herramientas_skill]
    if stream:
        payload["stream_options"] = (
            opciones_stream if opciones_stream is not None else {"include_usage": True}
        )
    if herramientas_skill and payload.get("n", 1) != 1:
        raise _error(400, "Las skills requieren n=1.")
    if compactar_contexto and payload.get("n", 1) != 1:
        raise _error(400, "La compactación requiere n=1.")

    reservada = False
    respuesta = None
    transferida = False
    metricas = MetricasChat()
    compactado = None
    try:
        await motor.reservar(catalogo, agente)
        reservada = True
        if compactar_contexto:
            try:
                compactado = await compactacion.compactar(
                    catalogo, agente, payload, config_general.COMPACTACION_UMBRAL,
                )
            except ErrorCompactacion as fallo:
                raise _error(fallo.estado, str(fallo)) from fallo
            if compactado is not None:
                payload["messages"] = compactado.mensajes
                mensajes_cliente = compactado.mensajes
                if historial and historial[0].get("role") == "system":
                    if len(historial) > len(mensajes):
                        mensajes_cliente = mensajes_cliente[1:]
                    else:
                        mensajes_cliente = [dict(mensajes[0]), *mensajes_cliente[1:]]
                compactado_cliente = ResultadoCompactacion(
                    mensajes_cliente, compactado.tokens_antes,
                    compactado.tokens_despues, compactado.contexto,
                )
        if herramientas_skill:
            incluir_uso = payload.get("stream_options", {}).get("include_usage", True)
            payload["stream"] = False
            payload.pop("stream_options", None)
            estado, datos = await _completar_con_herramientas(
                catalogo, payload, nombres_skill, skills_activas,
                agente.id, metricas, workspace_id, registrar_herramienta,
            )
            if compactado is not None:
                datos["contexto_compactado"] = _datos_compactacion(compactado_cliente)
            if stream:
                async def eventos_skill():
                    if compactado is not None:
                        yield _evento_compactacion(compactado_cliente)
                    async for evento in _eventos_sinteticos(datos, incluir_uso):
                        yield evento

                eventos = eventos_skill()

                async def finalizar_skill():
                    try:
                        metricas.registrar(agente.id)
                    finally:
                        await motor.liberar()

                transferida = True
                return FlujoChat(eventos, finalizar_skill, estado)
            metricas.registrar(agente.id)
            return estado, datos

        respuesta = await motor.enviar(catalogo, payload)
        if respuesta.status_code >= 400:
            contenido = await respuesta.aread()
            raise _error_de_llama(respuesta.status_code, contenido)

        if stream:
            if "text/event-stream" not in respuesta.headers.get("content-type", "").lower():
                logger.error("llama-server no devolvió un flujo SSE.")
                raise _error(502, "llama-server no devolvió un flujo SSE.")

            async def eventos():
                """Reenvía los bytes SSE sin alterar su formato."""
                try:
                    if compactado is not None:
                        yield _evento_compactacion(compactado_cliente)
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
                """Cierra la conexión, registra las métricas y libera la reserva."""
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
            logger.error("llama-server devolvió una respuesta JSON inválida.")
            raise _error(502, "llama-server devolvió una respuesta JSON inválida.") from fallo
        if not isinstance(datos, dict):
            raise _error(502, "llama-server devolvió una respuesta JSON inválida.")
        metricas.actualizar(datos)
        if compactado is not None:
            datos["contexto_compactado"] = _datos_compactacion(compactado_cliente)
        metricas.registrar(agente.id)
        return respuesta.status_code, datos
    except ErrorMotor as fallo:
        logger.error("No se pudo preparar llama-server: %s", fallo)
        raise _error(fallo.estado, str(fallo)) from fallo
    except httpx.TimeoutException as fallo:
        logger.error("Tiempo de espera agotado al conectar con llama-server: %s", fallo)
        raise _error(504, "llama-server excedió el tiempo de espera.") from fallo
    except httpx.RequestError as fallo:
        logger.error("Error de comunicación con llama-server: %s", fallo)
        raise _error(503, "No se pudo comunicar con llama-server.") from fallo
    finally:
        if not transferida and reservada:
            try:
                if respuesta is not None:
                    await respuesta.aclose()
            finally:
                await motor.liberar()


async def _completar_con_herramientas(
    configuracion, payload, permitidas, skills, agente_id, metricas, workspace_id,
    registrar_herramienta=None,
):
    """Ejecuta rondas acotadas de herramientas locales antes de devolver el chat."""
    for ronda in range(MAX_RONDAS):
        respuesta = await motor.enviar(configuracion, payload)
        estado = respuesta.status_code
        try:
            contenido = await respuesta.aread()
            if estado >= 400:
                raise _error_de_llama(estado, contenido)
            datos = json.loads(contenido)
        except (json.JSONDecodeError, UnicodeDecodeError) as fallo:
            raise _error(502, "llama-server devolvió una respuesta JSON inválida.") from fallo
        finally:
            await respuesta.aclose()
        if not isinstance(datos, dict) or not isinstance(datos.get("choices"), list) or not datos["choices"]:
            raise _error(502, "llama-server devolvió una respuesta de chat inválida.")
        eleccion = datos["choices"][0]
        mensaje = eleccion.get("message", {})
        llamadas = mensaje.get("tool_calls", []) if isinstance(mensaje, dict) else []
        if eleccion.get("finish_reason") != "tool_calls" or not llamadas:
            metricas.actualizar(datos)
            return estado, datos
        if not all(
            isinstance(llamada, dict)
            and isinstance(llamada.get("id"), str) and llamada["id"]
            and isinstance(llamada.get("function"), dict)
            and isinstance(llamada["function"].get("name"), str)
            for llamada in llamadas
        ):
            raise _error(502, "El agente generó llamadas de herramientas inválidas.")
        internas = [llamada["function"]["name"] in permitidas for llamada in llamadas]
        if any(internas) and not all(internas):
            raise _error(502, "El agente mezcló herramientas internas y del cliente.")
        if not any(internas):
            metricas.actualizar(datos)
            return estado, datos
        if ronda == MAX_RONDAS - 1:
            raise _error(502, "El agente superó el límite de rondas de herramientas.")

        payload["messages"].append(mensaje)
        if registrar_herramienta is not None:
            await registrar_herramienta(mensaje)
        for llamada in llamadas:
            funcion = llamada["function"]
            try:
                argumentos = json.loads(funcion["arguments"])
            except (json.JSONDecodeError, TypeError) as fallo:
                raise _error(502, "El agente generó argumentos inválidos para una herramienta.") from fallo
            if not isinstance(argumentos, dict):
                raise _error(502, "Los argumentos de la herramienta deben ser un objeto.")
            skill = None
            for nombre in skills:
                datos_skill = servicio_skills.obtener(nombre)
                if datos_skill and funcion["name"] in datos_skill["herramientas"]:
                    skill = nombre
                    break
            if skill is None:
                raise _error(403, "La herramienta no pertenece a una skill activa.")
            try:
                resultado = await servicio_skills.ejecutar(
                    skill, funcion["name"], argumentos, agente_id,
                    workspace_id=workspace_id,
                )
            except servicio_skills.ErrorSkill as fallo:
                logger.warning(
                    "Falló herramienta de skill: agente=%s skill=%s herramienta=%s.",
                    agente_id, skill, funcion["name"],
                )
                resultado = {"error": str(fallo)}
            else:
                logger.info(
                    "Herramienta de skill ejecutada: agente=%s skill=%s herramienta=%s.",
                    agente_id, skill, funcion["name"],
                )
            mensaje_herramienta = {
                "role": "tool", "tool_call_id": llamada["id"],
                "content": json.dumps(resultado, ensure_ascii=False),
            }
            payload["messages"].append(mensaje_herramienta)
            if registrar_herramienta is not None:
                await registrar_herramienta(mensaje_herramienta)
    raise _error(502, "No se pudo completar la ejecución de herramientas.")


async def _eventos_sinteticos(datos, incluir_uso):
    """Representa una respuesta con tools como flujo SSE compatible con OpenAI."""
    base = {
        "id": datos.get("id", "chatcmpl-local"),
        "object": "chat.completion.chunk",
        "created": datos.get("created", 0),
        "model": datos.get("model", "local"),
    }
    for eleccion in datos.get("choices", []):
        mensaje = eleccion.get("message", {})
        delta = {"role": "assistant"}
        if mensaje.get("content") is not None:
            delta["content"] = mensaje["content"]
        if mensaje.get("tool_calls"):
            delta["tool_calls"] = [
                {**llamada, "index": indice}
                for indice, llamada in enumerate(mensaje["tool_calls"])
            ]
        inicio = {
            **base, "choices": [{
                "index": eleccion.get("index", 0), "delta": delta, "finish_reason": None,
            }],
        }
        yield f"data: {json.dumps(inicio, ensure_ascii=False)}\n\n".encode("utf-8")
        final = {
            **base, "choices": [{
                "index": eleccion.get("index", 0), "delta": {},
                "finish_reason": eleccion.get("finish_reason", "stop"),
            }],
        }
        yield f"data: {json.dumps(final, ensure_ascii=False)}\n\n".encode("utf-8")
    if incluir_uso and isinstance(datos.get("usage"), dict):
        uso = {**base, "choices": [], "usage": datos["usage"]}
        yield f"data: {json.dumps(uso, ensure_ascii=False)}\n\n".encode("utf-8")
    yield b"data: [DONE]\n\n"


def _datos_compactacion(resultado: ResultadoCompactacion):
    return {
        "messages": resultado.mensajes,
        "tokens_antes": resultado.tokens_antes,
        "tokens_despues": resultado.tokens_despues,
        "contexto": resultado.contexto,
    }


def _evento_compactacion(resultado: ResultadoCompactacion) -> bytes:
    datos = json.dumps(_datos_compactacion(resultado), ensure_ascii=False)
    return f"event: contexto_compactado\ndata: {datos}\n\n".encode("utf-8")
