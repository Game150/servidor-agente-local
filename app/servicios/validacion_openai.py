"""Parámetros de generación compartidos por endpoints compatibles con OpenAI."""
import json
import math


PARAMETROS_CLIENTE = {
    "temperature", "top_p", "frequency_penalty", "presence_penalty", "n", "stop",
    "seed", "logit_bias", "response_format", "logprobs", "top_logprobs",
}


def validar_herramientas(herramientas: list) -> str | None:
    """Valida la estructura básica de las herramientas OpenAI antes de reenviarlas."""
    if not isinstance(herramientas, list):
        return "tools debe ser una lista de objetos."
    for herramienta in herramientas:
        if (
            not isinstance(herramienta, dict)
            or herramienta.get("type") != "function"
            or not isinstance(herramienta.get("function"), dict)
        ):
            return "Cada elemento de tools debe ser una herramienta function."
        funcion = herramienta["function"]
        nombre = funcion.get("name")
        if not isinstance(nombre, str) or not nombre.strip():
            return "Cada herramienta debe tener un nombre de función no vacío."
        if "parameters" in funcion and not isinstance(funcion["parameters"], dict):
            return "function.parameters debe ser un objeto."
    return None


def validar_parametros(cuerpo: dict) -> str | None:
    """Devuelve el primer error de validación, o None cuando los valores son válidos."""
    numericos = {"temperature", "top_p", "frequency_penalty", "presence_penalty"}
    for campo in numericos.intersection(cuerpo):
        valor = cuerpo[campo]
        if (
            isinstance(valor, bool) or not isinstance(valor, (int, float))
            or not math.isfinite(valor)
        ):
            return f"{campo} debe ser numérico finito."
    if "temperature" in cuerpo and cuerpo["temperature"] < 0:
        return "temperature no puede ser negativo."
    if "top_p" in cuerpo and not 0 <= cuerpo["top_p"] <= 1:
        return "top_p debe estar entre 0 y 1."
    for campo in ("frequency_penalty", "presence_penalty"):
        if campo in cuerpo and not -2 <= cuerpo[campo] <= 2:
            return f"{campo} debe estar entre -2 y 2."
    if "n" in cuerpo and (type(cuerpo["n"]) is not int or cuerpo["n"] < 1):
        return "n debe ser un entero positivo."
    if "n" in cuerpo and cuerpo["n"] > 8:
        return "n no puede superar 8."
    if "seed" in cuerpo and type(cuerpo["seed"]) is not int:
        return "seed debe ser un entero."
    if "stop" in cuerpo and not (
        isinstance(cuerpo["stop"], str)
        or isinstance(cuerpo["stop"], list)
        and all(isinstance(item, str) for item in cuerpo["stop"])
    ):
        return "stop debe ser texto o una lista de textos."
    if "logit_bias" in cuerpo and (
        not isinstance(cuerpo["logit_bias"], dict)
        or any(
            not isinstance(clave, str) or isinstance(valor, bool)
            or not isinstance(valor, (int, float)) or not math.isfinite(valor)
            for clave, valor in cuerpo["logit_bias"].items()
        )
    ):
        return "logit_bias debe ser un mapa de texto a número finito."
    if "response_format" in cuerpo and not isinstance(cuerpo["response_format"], dict):
        return "response_format debe ser un objeto."
    if "logprobs" in cuerpo and not isinstance(cuerpo["logprobs"], bool):
        return "logprobs debe ser un booleano."
    if "top_logprobs" in cuerpo and (
        type(cuerpo["top_logprobs"]) is not int or not 0 <= cuerpo["top_logprobs"] <= 20
    ):
        return "top_logprobs debe ser un entero entre 0 y 20."
    try:
        json.dumps(
            {clave: cuerpo[clave] for clave in PARAMETROS_CLIENTE if clave in cuerpo},
            allow_nan=False,
        )
    except (TypeError, ValueError):
        return "Los parámetros deben contener valores JSON finitos."
    return None
