# app/servicios/sistema.py
"""Operaciones de recursos, estado general y ciclo de vida del motor."""
import asyncio
import csv
import io
import json
import math
import shutil
import subprocess
from pathlib import Path

import psutil

from app.nucleo import config
from app.nucleo.registro import logger
from app.servicios.agentes import ErrorCatalogo, buscar_agente, cargar_catalogo
from app.servicios.motor_chat import ErrorMotor, motor


class ErrorSistema(Exception):
    def __init__(self, estado: int, mensaje: str):
        super().__init__(mensaje)
        self.estado = estado


def estado_motor() -> dict:
    return motor.estado()


def _ejecutar_comando_gpu(comando, fuente):
    try:
        proceso = subprocess.run(
            comando, capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=3, check=False,
        )
    except (OSError, subprocess.SubprocessError) as fallo:
        logger.warning("No se pudo consultar la GPU mediante %s: %s", fuente, fallo)
        return {"estado": "error", "fuente": fuente, "error": str(fallo)}
    if proceso.returncode:
        logger.warning("La consulta GPU mediante %s terminó con código %s.", fuente, proceso.returncode)
        return {
            "estado": "error", "fuente": fuente,
            "error": "La herramienta de consulta de GPU devolvió un error.",
        }
    try:
        if fuente == "nvidia-smi":
            filas = list(csv.reader(io.StringIO(proceso.stdout)))
            datos = [
                {
                    "nombre": fila[0].strip(),
                    "uso_porcentaje": _numero_gpu(fila[1]),
                    "memoria_total_mib": _numero_gpu(fila[2]),
                    "memoria_usada_mib": _numero_gpu(fila[3]),
                    "temperatura_celsius": _numero_gpu(fila[4]),
                }
                for fila in filas if len(fila) == 5
            ]
        else:
            datos = json.loads(proceso.stdout)
    except ValueError:
        logger.warning("La salida de %s no tiene el formato esperado.", fuente)
        return {"estado": "error", "fuente": fuente, "error": "La herramienta devolvió datos inválidos."}
    if not datos:
        return {"estado": "error", "fuente": fuente, "error": "La herramienta no reportó GPU."}
    return {"estado": "disponible", "fuente": fuente, "datos": datos}


def _numero_gpu(valor):
    try:
        numero = float(valor.strip())
    except ValueError:
        return None
    return numero if math.isfinite(numero) else None


def _informacion_gpu():
    candidatos = []
    for nombre in ("amd-smi", "nvidia-smi"):
        ejecutable = shutil.which(nombre)
        if ejecutable:
            candidatos.append((nombre, ejecutable))
    runtime = config.LLAMA_ROCM_RUNTIME_DIR
    if runtime is not None:
        runtime = Path(runtime)
        if not runtime.is_absolute():
            runtime = config.RAIZ / runtime
        for nombre in ("amd-smi.exe", "amd-smi"):
            ejecutable = runtime / nombre
            if ejecutable.is_file():
                candidatos.insert(0, ("amd-smi", str(ejecutable)))
                break

    errores = []
    for fuente, ejecutable in candidatos:
        comando = (
            [ejecutable, "metric", "--json"]
            if fuente == "amd-smi"
            else [
                ejecutable, "--query-gpu=name,utilization.gpu,memory.total,memory.used,temperature.gpu",
                "--format=csv,noheader,nounits",
            ]
        )
        resultado = _ejecutar_comando_gpu(comando, fuente)
        if resultado["estado"] == "disponible":
            return resultado
        errores.append(resultado)

    if errores:
        return {
            "estado": "error",
            "error": "No se pudo consultar la GPU con las herramientas disponibles.",
            "detalles": errores,
        }
    return {
        "estado": "no_disponible",
        "error": "No se encontró una herramienta compatible (amd-smi o nvidia-smi) en PATH o en el runtime ROCm.",
    }


def _recursos():
    try:
        memoria = psutil.virtual_memory()
        cpu = {
            "uso_porcentaje": psutil.cpu_percent(interval=0.1),
            "nucleos_logicos": psutil.cpu_count(logical=True),
        }
    except psutil.Error as fallo:
        logger.exception("No se pudieron consultar los recursos del sistema.")
        raise ErrorSistema(503, "No se pudieron consultar los recursos del sistema.") from fallo
    return {
        "cpu": cpu,
        "memoria": {
            "total_bytes": memoria.total,
            "usada_bytes": memoria.used,
            "disponible_bytes": memoria.available,
            "uso_porcentaje": memoria.percent,
        },
        "gpu": _informacion_gpu(),
    }


async def recursos_sistema() -> dict:
    """Consulta CPU, memoria y telemetría GPU disponible sin iniciar el motor."""
    return await asyncio.to_thread(_recursos)


async def estado_general() -> dict:
    try:
        catalogo = cargar_catalogo()
    except ErrorCatalogo as fallo:
        raise ErrorSistema(503, str(fallo)) from fallo
    return {
        "status": "ok", "agentes": len(catalogo.agentes),
        "motor": motor.estado(), "recursos": await recursos_sistema(),
    }


async def detener_motor() -> dict:
    """Espera a que terminen las respuestas activas; las nuevas esperan y luego pueden reiniciarlo."""
    estaba_activo = await motor.detener()
    mensaje = "Motor detenido." if estaba_activo else "El motor no estaba en ejecución."
    return {"mensaje": mensaje, "motor": motor.estado()}


async def precargar_agente(identificador: str) -> dict:
    """Carga el modelo del agente sin generar nada, para evitar la espera del primer mensaje."""
    try:
        catalogo = cargar_catalogo()
    except ErrorCatalogo as fallo:
        raise ErrorSistema(503, str(fallo)) from fallo
    agente = buscar_agente(catalogo, identificador)
    if agente is None:
        raise ErrorSistema(404, "No existe el agente.")
    try:
        await motor.reservar(catalogo, agente)
    except ErrorMotor as fallo:
        logger.error("No se pudo preparar llama-server: %s", fallo)
        raise ErrorSistema(fallo.estado, str(fallo)) from fallo
    try:
        return {"mensaje": "Agente listo.", "agente": agente.id, "motor": motor.estado()}
    finally:
        await motor.liberar()
