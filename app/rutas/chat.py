# app/rutas/chat.py
"""Ruta de chat compatible con OpenAI: POST /v1/chat/completions.

Esta capa solo valida el formato de la solicitud y delega en `servicios.chat`.
Campos admitidos:

    model                   id del agente (obligatorio)
    messages                historial completo (obligatorio)
    stream                  true para recibir la respuesta como flujo SSE
    max_completion_tokens   límite de salida; nunca supera el max_tokens del agente
    skills                  skills habilitadas que se activan para esta solicitud
    workspace_id            id del directorio de trabajo elegido por el cliente
    modo                    agente o planificacion; opcional para clientes anteriores
    tools                   definiciones de herramientas; se reenvían, no se ejecutan aquí
    stream_options          solo `include_usage` (booleano)

Cualquier otro campo se rechaza con 400 para no ignorar en silencio lo que el
cliente cree estar configurando (los parámetros de generación se definen en el agente).
"""
from app.nucleo.enrutador import Enrutador
from app.nucleo.errores import respuesta_error as error
from app.nucleo.respuestas import RespuestaStreaming
from app.servicios import chat
from app.servicios.validacion_openai import (
    PARAMETROS_CLIENTE, validar_parametros,
)

router = Enrutador()


@router.post("/v1/chat/completions")
async def completar_chat(solicitud):
    """Valida la solicitud, llama al servicio y devuelve JSON o un flujo SSE."""
    cuerpo = await solicitud.json()
    if not isinstance(cuerpo, dict):
        return error(400, "La solicitud debe ser un objeto JSON.")
    campos_no_admitidos = set(cuerpo) - {
        "model", "messages", "stream", "max_completion_tokens", "max_tokens",
        "stream_options", "tools", "skills", "workspace_id", "compactar_contexto", "modo",
        *PARAMETROS_CLIENTE,
    }
    if campos_no_admitidos:
        return error(400, "Campos no admitidos: " + ", ".join(sorted(campos_no_admitidos)) + ".")
    identificador = cuerpo.get("model")
    if not isinstance(identificador, str) or not identificador.strip():
        return error(400, "Debes especificar el agente en model.")
    mensajes = cuerpo.get("messages")
    if not isinstance(mensajes, list) or not mensajes or not all(isinstance(m, dict) for m in mensajes):
        return error(400, "messages debe ser una lista no vacía de objetos.")
    stream = cuerpo.get("stream", False)
    if not isinstance(stream, bool):
        return error(400, "stream debe ser un booleano.")
    compactar = cuerpo.get("compactar_contexto", False)
    if not isinstance(compactar, bool):
        return error(400, "compactar_contexto debe ser un booleano.")
    if "max_tokens" in cuerpo and "max_completion_tokens" in cuerpo:
        return error(400, "Usa max_tokens o max_completion_tokens, no ambos.")
    max_tokens = cuerpo.get("max_completion_tokens", cuerpo.get("max_tokens"))
    if max_tokens is not None and (type(max_tokens) is not int or max_tokens < 1):
        return error(400, "max_tokens debe ser un entero positivo.")
    problema_parametros = validar_parametros(cuerpo)
    if problema_parametros:
        return error(400, problema_parametros)
    herramientas = cuerpo.get("tools")
    skills = cuerpo.get("skills")
    if skills is not None and (
        not isinstance(skills, list)
        or any(not isinstance(skill, str) or not skill for skill in skills)
        or len(set(skills)) != len(skills)
    ):
        return error(400, "skills debe ser una lista de ids distintos.")
    modo = cuerpo.get("modo")
    if modo is not None and modo not in ("agente", "planificacion"):
        return error(400, "modo debe ser agente o planificacion.")
    workspace_id = cuerpo.get("workspace_id")
    if workspace_id is not None and (
        not isinstance(workspace_id, str) or not workspace_id.strip()
    ):
        return error(400, "workspace_id debe ser un id no vacío.")
    opciones_stream = cuerpo.get("stream_options")
    if opciones_stream is not None:
        if not stream:
            return error(400, "stream_options requiere stream=true.")
        if (
            not isinstance(opciones_stream, dict)
            or set(opciones_stream) - {"include_usage"}
            or ("include_usage" in opciones_stream and not isinstance(opciones_stream["include_usage"], bool))
        ):
            return error(400, "stream_options solo admite include_usage booleano.")

    try:
        resultado = await chat.completar_chat(
            chat.SolicitudChat(
                identificador=identificador, mensajes=mensajes, stream=stream,
                max_tokens=max_tokens, herramientas=herramientas, opciones_stream=opciones_stream,
                parametros_cliente={clave: cuerpo[clave] for clave in PARAMETROS_CLIENTE if clave in cuerpo},
                skills_solicitadas=skills, compactar_contexto=compactar, workspace_id=workspace_id,
                modo=modo,
            ),
        )
    except chat.ErrorChat as fallo:
        # El servicio ya arma el estado y el cuerpo de error en formato OpenAI.
        return fallo.estado, fallo.datos

    if isinstance(resultado, chat.FlujoChat):
        # La capa HTTP se encarga de cerrar el flujo al terminar o desconectarse.
        return RespuestaStreaming(
            resultado.eventos, estado=resultado.estado, finalizar=resultado.finalizar,
        )
    return resultado
