# app/rutas/completions.py
"""POST /v1/completions compatible con OpenAI."""
from app.nucleo.enrutador import Enrutador
from app.nucleo.errores import respuesta_error as error
from app.nucleo.respuestas import RespuestaStreaming
from app.servicios import completions
from app.servicios.chat import ErrorChat, FlujoChat
from app.servicios.validacion_openai import PARAMETROS_CLIENTE, validar_parametros


router = Enrutador()


@router.post("/v1/completions")
async def completar_texto(solicitud):
    cuerpo = await solicitud.json()
    if not isinstance(cuerpo, dict):
        return error(400, "La solicitud debe ser un objeto JSON.")
    permitidos = {
        "model", "prompt", "stream", "stream_options", "max_tokens",
        "max_completion_tokens", *PARAMETROS_CLIENTE,
    }
    desconocidos = set(cuerpo) - permitidos
    if desconocidos:
        return error(400, "Campos no admitidos: " + ", ".join(sorted(desconocidos)) + ".")
    identificador = cuerpo.get("model")
    if not isinstance(identificador, str) or not identificador.strip():
        return error(400, "Debes especificar el agente en model.")
    prompt = cuerpo.get("prompt")
    if not (
        isinstance(prompt, str) and prompt
        or isinstance(prompt, list) and prompt and all(isinstance(item, str) for item in prompt)
    ):
        return error(400, "prompt debe ser texto o una lista no vacía de textos.")
    stream = cuerpo.get("stream", False)
    if not isinstance(stream, bool):
        return error(400, "stream debe ser un booleano.")
    if "max_tokens" in cuerpo and "max_completion_tokens" in cuerpo:
        return error(400, "Usa max_tokens o max_completion_tokens, no ambos.")
    max_tokens = cuerpo.get("max_completion_tokens", cuerpo.get("max_tokens"))
    if max_tokens is not None and (type(max_tokens) is not int or max_tokens < 1):
        return error(400, "max_tokens debe ser un entero positivo.")
    problema = validar_parametros(cuerpo)
    if problema:
        return error(400, problema)
    opciones_stream = cuerpo.get("stream_options")
    if opciones_stream is not None and (
        not stream or not isinstance(opciones_stream, dict)
        or set(opciones_stream) - {"include_usage"}
        or ("include_usage" in opciones_stream and not isinstance(opciones_stream["include_usage"], bool))
    ):
        return error(400, "stream_options requiere streaming y solo admite include_usage booleano.")
    try:
        resultado = await completions.completar_texto(
            identificador, prompt, stream, max_tokens,
            {clave: cuerpo[clave] for clave in PARAMETROS_CLIENTE if clave in cuerpo},
            opciones_stream,
        )
    except ErrorChat as fallo:
        return fallo.estado, fallo.datos
    if isinstance(resultado, FlujoChat):
        return RespuestaStreaming(
            resultado.eventos, estado=resultado.estado, finalizar=resultado.finalizar,
        )
    return resultado