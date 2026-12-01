# app/servicios/logs_motor.py
"""Salida de llama-server: se guarda completa en un archivo y se resume en la consola."""
import asyncio
import re
from datetime import datetime
from pathlib import Path
from typing import TextIO

from app.nucleo.registro import logger

# Formato del build actual: "0.00.938.721 I mensaje" (tiempo, nivel, mensaje).
_LINEA = re.compile(r"^\s*\d+\.\d+\.\d+\.\d+\s+([A-Z])\s+(.*)$")
_METRICA = re.compile(
    r"(prompt eval time|eval time) =\s+[\d.]+ ms /\s+(\d+) tokens"
    r"(?:\s+\([\s\d.]+ ms per token,\s+([\d.]+) tokens per second\))?"
)


def resumir_linea(linea: str) -> str | None:
    """Convierte eventos técnicos seleccionados en mensajes legibles; el resto solo va al archivo."""
    texto = linea.rstrip()
    if not texto:
        return None
    coincidencia = _LINEA.match(texto)
    nivel, mensaje = coincidencia.groups() if coincidencia else ("", texto)

    if "print_timing:" in mensaje:
        metrica = _METRICA.search(mensaje)
        if not metrica:
            return None
        tipo, tokens, velocidad = metrica.groups()
        etiqueta = "Lectura del contexto" if tipo == "prompt eval time" else "Generación"
        ritmo = f"{velocidad} tokens/s" if velocidad else "velocidad no informada"
        return f"{etiqueta}: {ritmo} ({tokens} tokens)"
    asignacion = re.search(
        r"layer (\d+) is assigned to device (\S+) but Flash Attention .*"
        r"assigned to device (\S+)",
        mensaje,
    )
    if asignacion:
        capa, dispositivo, flash = asignacion.groups()
        return (
            f"Aceleración: capa {capa} asignada a {dispositivo}; "
            f"Flash Attention asignado a {flash}."
        )
    if "ggml_cuda_init: found" in mensaje:
        return "GPU: " + mensaje.split("found", 1)[1].strip().rstrip(":")
    dispositivo = re.search(r"Device \d+: (.+?),", mensaje)
    if dispositivo:
        return f"GPU: {dispositivo.group(1)}"
    capas = re.search(r"offloaded (\d+)/(\d+) layers to GPU", mensaje)
    if capas:
        return f"Capas en GPU: {capas.group(1)} de {capas.group(2)}."
    if "model loaded" in mensaje:
        return "Modelo preparado."
    if "listening on " in mensaje:
        return f"Motor disponible en {mensaje.split('listening on ', 1)[1].strip()}."
    if "load_model: initializing" in mensaje:
        contexto = re.search(r"n_ctx_slot = (\d+)", mensaje)
        return f"Contexto preparado: {contexto.group(1)} tokens." if contexto else "Contexto preparado."
    if "llama threadpool init" in mensaje:
        hilos = re.search(r"n_threads = (\d+)", mensaje)
        return f"CPU: usando {hilos.group(1)} hilos." if hilos else "CPU preparada."
    if "failed to fit params" in mensaje:
        return "No hay memoria suficiente para descargar todo en GPU; parte del modelo puede quedar en CPU."
    if "Template supports tool calls but does not natively describe tools" in mensaje:
        return "La plantilla admite herramientas, pero puede no describirlas correctamente."
    if nivel == "E":
        return f"Error del motor: {mensaje.strip()}"
    return None


def _abrir_registro(ruta: Path, max_bytes: int) -> TextIO:
    ruta.parent.mkdir(parents=True, exist_ok=True)
    if ruta.exists() and ruta.stat().st_size > max_bytes:
        ruta.replace(ruta.with_name(ruta.name + ".1"))
    return ruta.open("a", encoding="utf-8", buffering=1)


async def volcar_salida(
    flujo: asyncio.StreamReader, ruta: Path | None, encabezado: str, max_bytes: int,
) -> None:
    """Lee hasta el final del flujo; nunca deja de vaciarlo para no bloquear a llama-server.

    Las escrituras van a un hilo porque la carpeta de logs puede estar en una unidad de red.
    """
    archivo = None
    if ruta is not None:
        try:
            archivo = await asyncio.to_thread(_abrir_registro, ruta, max_bytes)
            await asyncio.to_thread(archivo.write, encabezado)
        except OSError as fallo:
            logger.warning("No se pudo abrir el log de llama-server: %s", fallo)
            archivo = None
    try:
        while True:
            try:
                bruto = await flujo.readline()
            except ValueError:
                continue  # línea más larga que el límite del lector; ya se descartó
            if not bruto:
                return
            linea = bruto.decode("utf-8", errors="replace")
            if archivo is not None:
                try:
                    await asyncio.to_thread(archivo.write, linea)
                except OSError as fallo:
                    logger.warning("Se dejó de escribir el log de llama-server: %s", fallo)
                    archivo = None
            resumen = resumir_linea(linea)
            if resumen:
                registrar = logger.warning if resumen.startswith("Error del motor") else logger.info
                registrar("[llama.cpp] %s", resumen)
    finally:
        if archivo is not None:
            await asyncio.to_thread(archivo.close)


def encabezado_arranque(agente_id: str, argumentos: list[str]) -> str:
    return (
        f"\n=== {datetime.now().isoformat(timespec='seconds')} agente={agente_id} ===\n"
        f"{' '.join(argumentos)}\n"
    )
