"""Servicio de chat: valida el agente, coordina el motor y procesa sus respuestas."""
import json
from contextlib import AsyncExitStack, asynccontextmanager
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
from app.servicios.configuracion_chat import Agente, ConfiguracionChat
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


@dataclass
class SolicitudChat:
    identificador: str
    mensajes: list[dict]
    stream: bool
    max_tokens: int | None = None
    herramientas: list[dict] | None = None
    opciones_stream: dict[str, bool] | None = None
    parametros_cliente: dict | None = None
    skills_solicitadas: list[str] | None = None
    compactar_contexto: bool = False
    workspace_id: str | None = None
    registrar_herramienta: Callable[[dict], Awaitable[None]] | None = None
    modo: str | None = None


_HERRAMIENTAS_PLANIFICACION = frozenset({
    "archivos_listar", "archivos_leer", "archivos_glob", "archivos_buscar", "archivos_grep",
    "web_search", "web_fetch", "memoria_buscar", "memoria_guardar",
})


@dataclass
class _ChatPreparado:
    solicitud: SolicitudChat
    catalogo: ConfiguracionChat
    agente: Agente
    skills: list[str]
    nombres_skill: set[str]
    historial: list[dict]
    payload: dict


@dataclass
class _FlujoPendiente:
    eventos: AsyncGenerator[bytes, None]
    estado: int
    directo: bool


def _preparar(solicitud: SolicitudChat) -> _ChatPreparado:
    try:
        catalogo = cargar_catalogo()
    except ErrorCatalogo as fallo:
        raise _error(503, "No se pudo cargar la configuración de chat.") from fallo
    agente = buscar_agente(catalogo, solicitud.identificador)
    if agente is None:
        raise _error(404, "No existe el agente.")
    skills, instrucciones, herramientas_skill = _preparar_skills(solicitud, agente)
    nombres_skill = {item["function"]["name"] for item in herramientas_skill}
    historial = _preparar_historial(solicitud, agente, instrucciones)
    herramientas_cliente = solicitud.herramientas if solicitud.herramientas is not None else []
    problema = validar_herramientas(herramientas_cliente)
    if problema:
        raise _error(400, problema)
    if solicitud.modo == "planificacion" and any(
        herramienta["function"]["name"] not in ("preguntar_usuario", "actualizar_plan")
        for herramienta in herramientas_cliente
    ):
        raise _error(400, "El modo planificación no admite herramientas externas de modificación.")
    if solicitud.modo == "agente" and not any(
        herramienta["function"]["name"] in ("archivos_crear", "archivos_editar")
        for herramienta in herramientas_cliente
    ):
        historial[0]["content"] += (
            "\n\nNo puedes proponer ediciones en esta conversación. Para editar, "
            "pide al usuario crear una sesión con archivos y un workspace seleccionados."
        )
    nombres_cliente = {herramienta["function"]["name"] for herramienta in herramientas_cliente}
    if nombres_cliente.intersection(nombres_skill):
        raise _error(400, "tools contiene nombres reservados por las skills activas.")
    if agente.perfil_prompt == "desarrollo" and not herramientas_cliente and not herramientas_skill:
        historial[0]["content"] += (
            "\n\nEn esta solicitud no hay herramientas disponibles. No tienes acceso a archivos, "
            "directorios, comandos ni búsqueda web; no afirmes haberlos consultado o ejecutado."
        )
    payload = _preparar_payload(solicitud, agente, historial, herramientas_cliente, herramientas_skill)
    return _ChatPreparado(solicitud, catalogo, agente, skills, nombres_skill, historial, payload)


def _preparar_skills(solicitud: SolicitudChat, agente: Agente):
    try:
        skills_activas = (
            list(agente.skills) if solicitud.skills_solicitadas is None else solicitud.skills_solicitadas
        )
        instrucciones, herramientas = servicio_skills.preparar(skills_activas)
    except servicio_skills.ErrorSkill as fallo:
        raise _error(fallo.estado, str(fallo)) from fallo
    if solicitud.modo == "planificacion" and any(
        item["function"]["name"] not in _HERRAMIENTAS_PLANIFICACION for item in herramientas
    ):
        raise _error(403, "Una skill solicitada contiene herramientas no permitidas en planificación.")
    if solicitud.modo is not None:
        instrucciones += (
            "\n\nModo planificación: investiga y planifica sin modificar archivos. "
            "Guarda recuerdos solo si el usuario lo solicita."
            if solicitud.modo == "planificacion" else
            "\n\nModo agente: trabaja con las herramientas disponibles; "
            "los cambios de archivos requieren aprobación explícita."
        )
        if solicitud.workspace_id is None:
            herramientas = [
                item for item in herramientas if not item["function"]["name"].startswith("archivos_")
            ]
            instrucciones += (
                "\n\nNo hay workspace seleccionado: no puedes leer, crear ni editar archivos. "
                "Si necesitas trabajar con archivos, pide al usuario que seleccione un workspace."
            )
    if any(item["function"]["name"].startswith("archivos_") for item in herramientas):
        if not config_general.API_KEY:
            raise _error(403, "Configure API_KEY para usar las herramientas de archivos.")
        if solicitud.workspace_id is None:
            raise _error(400, "workspace_id es obligatorio para las herramientas de archivos.")
        try:
            workspace = servicio_skills.resolver_workspace(solicitud.workspace_id)
        except servicio_skills.ErrorSkill as fallo:
            raise _error(fallo.estado, str(fallo)) from fallo
        instrucciones += (
            f"\n\nWorkspace activo: {workspace.nombre} (id: {workspace.id}). "
            "El workspace ya está seleccionado. Usa rutas relativas a su raíz, no rutas absolutas "
            "ni el nombre o id para indicar el workspace. Para listar la raíz, llama "
            "archivos_listar sin ruta o con ruta '.'. Una ruta inexistente dentro del workspace "
            "no significa que el workspace seleccionado no exista."
        )
    return skills_activas, instrucciones, herramientas


def _preparar_historial(solicitud: SolicitudChat, agente: Agente, instrucciones: str):
    historial = aplicar_prompt_sistema(solicitud.mensajes, {
        "perfil_prompt": agente.perfil_prompt,
        "system_prompt": agente.system_prompt,
    })
    if instrucciones:
        if historial and historial[0].get("role") == "system" and isinstance(
            historial[0].get("content"), str,
        ):
            historial[0]["content"] += "\n\n" + instrucciones
        else:
            historial.insert(0, {"role": "system", "content": instrucciones})
    return historial


def _preparar_payload(solicitud, agente, historial, herramientas_cliente, herramientas_skill):
    payload = {
        **agente.parametros, "model": "local", "messages": historial, "stream": solicitud.stream,
    }
    if not agente.forzar_parametros:
        payload.update(solicitud.parametros_cliente or {})
    if solicitud.max_tokens is not None:
        limite_agente = agente.parametros.get("max_tokens")
        payload["max_tokens"] = (
            min(solicitud.max_tokens, limite_agente) if limite_agente is not None else solicitud.max_tokens
        )
    if herramientas_cliente or herramientas_skill:
        payload["tools"] = [*herramientas_cliente, *herramientas_skill]
    if solicitud.stream:
        payload["stream_options"] = (
            solicitud.opciones_stream if solicitud.opciones_stream is not None else {"include_usage": True}
        )
    if herramientas_skill and payload.get("n", 1) != 1:
        raise _error(400, "Las skills requieren n=1.")
    if solicitud.compactar_contexto and payload.get("n", 1) != 1:
        raise _error(400, "La compactación requiere n=1.")
    return payload


@asynccontextmanager
async def _reservar_motor(catalogo, agente):
    await motor.reservar(catalogo, agente)
    try:
        yield
    finally:
        await motor.liberar()


async def completar_chat(solicitud: SolicitudChat | str, *args, **kwargs):
    """Genera una conversación; acepta también la firma anterior por compatibilidad."""
    if not isinstance(solicitud, SolicitudChat):
        solicitud = SolicitudChat(solicitud, *args, **kwargs)
    elif args or kwargs:
        raise TypeError("SolicitudChat no admite argumentos adicionales.")
    preparado = _preparar(solicitud)
    metricas = MetricasChat()
    try:
        async with AsyncExitStack() as recursos:
            await recursos.enter_async_context(_reservar_motor(preparado.catalogo, preparado.agente))
            compactado = await _compactar(preparado)
            if preparado.nombres_skill:
                resultado = await _responder_con_skills(preparado, compactado, metricas)
            else:
                resultado = await _responder_directo(preparado, compactado, metricas, recursos)
            if isinstance(resultado, _FlujoPendiente):
                return _transferir_flujo(resultado, recursos.pop_all(), metricas, preparado.agente.id)
            return resultado
    except ErrorMotor as fallo:
        logger.error("No se pudo preparar llama-server: %s", fallo)
        raise _error(fallo.estado, str(fallo)) from fallo
    except httpx.TimeoutException as fallo:
        logger.error("Tiempo de espera agotado al conectar con llama-server: %s", fallo)
        raise _error(504, "llama-server excedió el tiempo de espera.") from fallo
    except httpx.RequestError as fallo:
        logger.error("Error de comunicación con llama-server: %s", fallo)
        raise _error(503, "No se pudo comunicar con llama-server.") from fallo


def _transferir_flujo(flujo, recursos, metricas, agente_id):
    async def finalizar():
        try:
            if flujo.directo:
                metricas.terminar()
            metricas.registrar(agente_id)
        finally:
            await recursos.aclose()

    return FlujoChat(flujo.eventos, finalizar, flujo.estado)


async def _compactar(preparado: _ChatPreparado):
    if not preparado.solicitud.compactar_contexto:
        return None
    try:
        resultado = await compactacion.compactar(
            preparado.catalogo, preparado.agente, preparado.payload, config_general.COMPACTACION_UMBRAL,
        )
    except ErrorCompactacion as fallo:
        raise _error(fallo.estado, str(fallo)) from fallo
    if resultado is None:
        return None
    preparado.payload["messages"] = resultado.mensajes
    return _compactado_cliente(preparado, resultado)


def _compactado_cliente(preparado: _ChatPreparado, resultado: ResultadoCompactacion):
    mensajes = resultado.mensajes
    if preparado.historial and preparado.historial[0].get("role") == "system":
        if len(preparado.historial) > len(preparado.solicitud.mensajes):
            mensajes = mensajes[1:]
        else:
            mensajes = [dict(preparado.solicitud.mensajes[0]), *mensajes[1:]]
    return ResultadoCompactacion(
        mensajes, resultado.tokens_antes, resultado.tokens_despues, resultado.contexto,
    )


async def _responder_con_skills(preparado, compactado, metricas):
    payload = preparado.payload
    incluir_uso = payload.get("stream_options", {}).get("include_usage", True)
    payload["stream"] = False
    payload.pop("stream_options", None)
    estado, datos = await _completar_con_herramientas(
        preparado.catalogo, payload, preparado.nombres_skill, preparado.skills,
        preparado.agente.id, metricas, preparado.solicitud.workspace_id,
        preparado.solicitud.registrar_herramienta,
    )
    if compactado is not None:
        datos["contexto_compactado"] = _datos_compactacion(compactado)
    if preparado.solicitud.stream:
        return _FlujoPendiente(_eventos_skill(datos, incluir_uso, compactado), estado, False)
    metricas.registrar(preparado.agente.id)
    return estado, datos


async def _eventos_skill(datos, incluir_uso, compactado):
    if compactado is not None:
        yield _evento_compactacion(compactado)
    async for evento in _eventos_sinteticos(datos, incluir_uso):
        yield evento


async def _responder_directo(preparado, compactado, metricas, recursos):
    respuesta = await motor.enviar(preparado.catalogo, preparado.payload)
    recursos.push_async_callback(respuesta.aclose)
    if respuesta.status_code >= 400:
        raise _error_de_llama(respuesta.status_code, await respuesta.aread())
    if preparado.solicitud.stream:
        if "text/event-stream" not in respuesta.headers.get("content-type", "").lower():
            logger.error("llama-server no devolvió un flujo SSE.")
            raise _error(502, "llama-server no devolvió un flujo SSE.")
        return _FlujoPendiente(
            _eventos_directos(respuesta, compactado, metricas), respuesta.status_code, True,
        )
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
        datos["contexto_compactado"] = _datos_compactacion(compactado)
    metricas.registrar(preparado.agente.id)
    return respuesta.status_code, datos


async def _eventos_directos(respuesta, compactado, metricas):
    try:
        if compactado is not None:
            yield _evento_compactacion(compactado)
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


async def _completar_con_herramientas(
    configuracion, payload, permitidas, skills, agente_id, metricas, workspace_id,
    registrar_herramienta=None,
):
    """Ejecuta rondas acotadas de herramientas locales antes de devolver el chat."""
    for ronda in range(MAX_RONDAS):
        estado, datos = await _leer_ronda(configuracion, payload)
        eleccion = datos["choices"][0]
        mensaje = eleccion.get("message", {})
        llamadas = mensaje.get("tool_calls", []) if isinstance(mensaje, dict) else []
        if llamadas and (
            not isinstance(llamadas, list) or eleccion.get("finish_reason") != "tool_calls"
        ):
            raise _error(502, "El agente generó llamadas de herramientas inconsistentes.")
        if eleccion.get("finish_reason") != "tool_calls" or not llamadas:
            metricas.actualizar(datos)
            return estado, datos
        if not _son_llamadas_internas(llamadas, permitidas):
            metricas.actualizar(datos)
            return estado, datos
        if ronda == MAX_RONDAS - 1:
            raise _error(502, "El agente superó el límite de rondas de herramientas.")

        payload["messages"].append(mensaje)
        if registrar_herramienta is not None:
            await registrar_herramienta(mensaje)
        for llamada in llamadas:
            mensaje_herramienta = await _ejecutar_llamada(llamada, skills, agente_id, workspace_id)
            payload["messages"].append(mensaje_herramienta)
            if registrar_herramienta is not None:
                await registrar_herramienta(mensaje_herramienta)
    raise _error(502, "No se pudo completar la ejecución de herramientas.")


async def _leer_ronda(configuracion, payload):
    respuesta = await motor.enviar(configuracion, payload)
    try:
        contenido = await respuesta.aread()
        if respuesta.status_code >= 400:
            raise _error_de_llama(respuesta.status_code, contenido)
        datos = json.loads(contenido)
    except (json.JSONDecodeError, UnicodeDecodeError) as fallo:
        raise _error(502, "llama-server devolvió una respuesta JSON inválida.") from fallo
    finally:
        await respuesta.aclose()
    if (
        not isinstance(datos, dict) or not isinstance(datos.get("choices"), list)
        or len(datos["choices"]) != 1 or not isinstance(datos["choices"][0], dict)
    ):
        raise _error(502, "llama-server devolvió una respuesta de chat inválida.")
    return respuesta.status_code, datos


def _son_llamadas_internas(llamadas, permitidas):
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
    return any(internas)


async def _ejecutar_llamada(llamada, skills, agente_id, workspace_id):
    funcion = llamada["function"]
    skill = None
    for nombre in skills:
        datos_skill = servicio_skills.obtener(nombre)
        if datos_skill and funcion["name"] in datos_skill["herramientas"]:
            skill = nombre
            break
    if skill is None:
        raise _error(403, "La herramienta no pertenece a una skill activa.")
    try:
        try:
            argumentos = json.loads(funcion.get("arguments"))
        except (json.JSONDecodeError, TypeError) as fallo:
            raise servicio_skills.ErrorSkill(
                "Argumentos inválidos: envía un objeto JSON válido.",
                codigo="argumentos_invalidos",
            ) from fallo
        if not isinstance(argumentos, dict):
            raise servicio_skills.ErrorSkill(
                "Argumentos inválidos: envía un objeto JSON válido.",
                codigo="argumentos_invalidos",
            )
        resultado = await servicio_skills.ejecutar(
            skill, funcion["name"], argumentos, agente_id, workspace_id=workspace_id,
        )
    except servicio_skills.ErrorSkill as fallo:
        logger.warning(
            "Falló herramienta de skill: agente=%s skill=%s herramienta=%s estado=%s categoria=%s.",
            agente_id, skill, funcion["name"], fallo.estado, fallo.codigo,
        )
        resultado = {"error": str(fallo)}
    else:
        logger.info(
            "Herramienta de skill ejecutada: agente=%s skill=%s herramienta=%s.",
            agente_id, skill, funcion["name"],
        )
    return {
        "role": "tool", "tool_call_id": llamada["id"],
        "content": json.dumps(resultado, ensure_ascii=False),
    }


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
