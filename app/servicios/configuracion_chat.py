"""Carga y valida la configuración del servidor y de los agentes.

Un *agente* es un archivo YAML en `AGENTES_DIR` que une un modelo GGUF con sus
parámetros de generación y las opciones con que se inicia llama-server:

    id: mi-agente              # nombre que el cliente envía en el campo `model`
    modelo: Qwen\\qwen3.5.gguf  # nombre, ruta relativa a MODELOS_DIR o ruta absoluta
    parametros:                # se envían a llama-server en cada solicitud
      temperature: 0.7
      max_tokens: 2048
    motor:                     # argumentos de arranque de llama-server
      gpu_layers: 99

Todo se valida acá y se rechaza lo desconocido, para no ignorar en silencio campos
que todavía no están implementados.
"""
import json
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from app.nucleo import config
from app.nucleo.ruta_portable import RutaPortable


# Campos que el API controla; un agente no puede fijarlos en `parametros`.
CAMPOS_RESERVADOS = {
    "model", "messages", "stream", "stream_options", "tools", "max_completion_tokens",
    "compactar_contexto", "skills",
}
CAMPOS_AGENTE = {
    "id", "nombre", "descripcion", "modelo", "parametros", "motor",
    "perfil_prompt", "system_prompt", "forzar_parametros", "skills",
}
# Opciones numéricas del motor: nombre en el YAML -> (argumento de llama-server, mínimo).
OPCIONES_ENTERAS = {
    "ctx_size": ("--ctx-size", 256),
    "batch_size": ("--batch-size", 1),
    "ubatch_size": ("--ubatch-size", 1),
    "parallel": ("--parallel", 1),
    "threads": ("--threads", 1),
    "threads_batch": ("--threads-batch", 1),
}
OPCIONES_TEXTO = {"cache_type_k": "--cache-type-k", "cache_type_v": "--cache-type-v"}
# Opciones cuyo valor controla el API o se genera desde los campos tipados del YAML.
OPCIONES_RESERVADAS = {
    "-m", "--model", "--host", "--port", "-p",
}
ALIAS_OPCIONES_MOTOR = {
    "-m": "--model",
    "-p": "--port",
    "-c": "--ctx-size",
    "-b": "--batch-size",
    "-ub": "--ubatch-size",
    "-np": "--parallel",
    "-t": "--threads",
    "-tb": "--threads-batch",
    "-ngl": "--n-gpu-layers",
    "-fa": "--flash-attn",
}


@dataclass(frozen=True)
class MotorConfig:
    """Argumentos de línea de comandos que se agregan al iniciar llama-server."""

    argumentos: tuple[str, ...] = ()
    ctx_size: int | None = None
    parallel: int = 1


@dataclass(frozen=True)
class Agente:
    """Agente ya validado, con la ruta del modelo resuelta."""

    id: str
    modelo: Path
    parametros: dict
    motor: MotorConfig = field(default_factory=MotorConfig)
    nombre: str | None = None
    descripcion: str | None = None
    perfil_prompt: str | None = None
    system_prompt: str | None = None
    forzar_parametros: bool = False
    skills: tuple[str, ...] = ()


@dataclass(frozen=True)
class ConfiguracionChat:
    """Configuración completa y validada: servidor, motor, agentes y carpetas.

    Los campos con valor por defecto son opcionales para poder construirla en
    pruebas; `cargar_configuracion()` siempre los completa.
    """

    ejecutable: Path
    puerto: int
    espera_inicio: int
    agentes: tuple[Agente, ...]
    rocm_runtime_dir: Path | None = None
    # Segundos sin recibir datos de llama-server antes de abortar (None = sin límite).
    timeout_inactividad: float | None = None
    directorio_logs: Path | None = None
    log_max_bytes: int = 5 * 1024 * 1024
    directorio_modelos: Path | None = None
    cache_modelos_segundos: float = 30.0


def _ruta(valor, nombre, base):
    """Convierte a Path; las rutas relativas se resuelven desde `base`."""
    if not isinstance(valor, (str, Path)) or not str(valor).strip():
        raise ValueError(f"{nombre} debe ser una ruta no vacía.")
    resultado = RutaPortable.convertir(valor).expanduser()
    return resultado if resultado.is_absolute() else base / resultado


def _motor(bruto, archivo: str) -> MotorConfig:
    """Valida la sección `motor` de un agente y la traduce a argumentos de llama-server."""
    if bruto is None:
        bruto = {}
    if not isinstance(bruto, dict):
        raise ValueError(f"{archivo}: motor debe ser un mapa.")
    permitidos = {
        *OPCIONES_ENTERAS, *OPCIONES_TEXTO, "gpu_layers", "flash_attn", "extra_args",
    }
    desconocidos = set(bruto) - permitidos
    if desconocidos:
        raise ValueError(f"{archivo}: opciones de motor no soportadas: {desconocidos}.")

    argumentos = []
    for campo, (opcion, minimo) in OPCIONES_ENTERAS.items():
        valor = bruto.get(campo)
        if valor is not None:
            if type(valor) is not int or valor < minimo:
                raise ValueError(f"{archivo}: motor.{campo} debe ser un entero >= {minimo}.")
            argumentos.extend((opcion, str(valor)))
    for campo, opcion in OPCIONES_TEXTO.items():
        valor = bruto.get(campo)
        if valor is not None:
            if not isinstance(valor, str) or not valor.strip():
                raise ValueError(f"{archivo}: motor.{campo} debe ser texto no vacío.")
            argumentos.extend((opcion, valor))
    gpu = bruto.get("gpu_layers")
    if gpu is not None:
        if gpu != "auto" and (type(gpu) is not int or gpu < -1):
            raise ValueError(f"{archivo}: motor.gpu_layers debe ser un entero >= -1 o auto.")
        argumentos.extend(("--n-gpu-layers", str(gpu)))
    flash = bruto.get("flash_attn")
    if isinstance(flash, bool):
        flash = "on" if flash else "off"
    if flash is not None:
        if flash not in ("on", "off", "auto"):
            raise ValueError(f"{archivo}: motor.flash_attn debe ser on, off o auto.")
        argumentos.extend(("--flash-attn", flash))
    extra = bruto.get("extra_args", [])
    if not isinstance(extra, list) or not all(
        isinstance(valor, (str, int, float)) and not isinstance(valor, bool) for valor in extra
    ):
        raise ValueError(f"{archivo}: motor.extra_args debe ser una lista de argumentos.")
    opciones_administradas = {
        *OPCIONES_RESERVADAS, *OPCIONES_ENTERAS.keys(), *OPCIONES_TEXTO.keys(),
        "--n-gpu-layers", "--flash-attn", *ALIAS_OPCIONES_MOTOR,
    }
    opciones_administradas.update(
        opcion for opcion, _ in OPCIONES_ENTERAS.values()
    )
    opciones_administradas.update(OPCIONES_TEXTO.values())
    for valor in map(str, extra):
        if any(
            valor == opcion or valor.startswith(opcion + "=")
            or (
                not valor.startswith("--") and opcion in ALIAS_OPCIONES_MOTOR
                and valor.startswith(opcion) and len(valor) > len(opcion)
            )
            for opcion in opciones_administradas
        ):
            raise ValueError(
                f"{archivo}: motor.extra_args no puede cambiar modelo, host ni puerto "
                "ni duplicar opciones administradas del motor."
            )
        argumentos.append(valor)
    return MotorConfig(
        tuple(argumentos), bruto.get("ctx_size"), bruto.get("parallel", 1),
    )


def cargar_configuracion() -> ConfiguracionChat:
    """Lee `config.py` y los YAML de agentes, y devuelve la configuración validada.

    Se llama en cada solicitud, así que los cambios en los YAML se aplican sin
    reiniciar el API. No abre ni comprueba los archivos de modelos: eso se hace
    al iniciar el motor, para que listar agentes sea rápido aunque la unidad de
    red de los modelos no esté disponible.

    Lanza `ValueError` o `FileNotFoundError` con un mensaje que indica el archivo
    y el campo con el problema.
    """
    puerto = config.LLAMA_PUERTO
    espera = config.ESPERA_INICIO
    if type(puerto) is not int or not 1 <= puerto <= 65535:
        raise ValueError("puerto debe ser un entero entre 1 y 65535.")
    if type(espera) is not int or espera < 1:
        raise ValueError("espera_inicio debe ser un entero positivo.")

    directorio_modelos = _ruta(config.MODELOS_DIR, "MODELOS_DIR", config.RAIZ)
    directorio_agentes = _ruta(config.AGENTES_DIR, "AGENTES_DIR", config.RAIZ)
    if not directorio_agentes.is_dir():
        raise FileNotFoundError(f"No existe el directorio de agentes: {directorio_agentes}")
    archivos = sorted(
        archivo for archivo in directorio_agentes.iterdir()
        if archivo.is_file() and archivo.suffix.lower() in (".yaml", ".yml")
    )
    if not archivos:
        raise ValueError(f"No hay agentes YAML en {directorio_agentes}.")

    agentes = []
    ids = set()
    for archivo in archivos:
        try:
            with archivo.open(encoding="utf-8") as contenido:
                entrada = yaml.safe_load(contenido)
        except yaml.YAMLError as fallo:
            raise ValueError(f"{archivo.name}: YAML inválido.") from fallo
        if not isinstance(entrada, dict):
            raise ValueError(f"{archivo.name}: el agente debe ser un mapa.")
        desconocidos = set(entrada) - CAMPOS_AGENTE
        if desconocidos:
            raise ValueError(f"{archivo.name}: campos no soportados: {desconocidos}.")
        identificador = entrada.get("id")
        if not isinstance(identificador, str) or not identificador.strip():
            raise ValueError(f"{archivo.name}: id debe ser texto no vacío.")
        if identificador in ids:
            raise ValueError(f"{archivo.name}: el id {identificador!r} está repetido.")
        ids.add(identificador)
        for campo in ("nombre", "descripcion"):
            if campo in entrada and (
                not isinstance(entrada[campo], str) or not entrada[campo].strip()
            ):
                raise ValueError(f"{archivo.name}: {campo} debe ser texto no vacío.")
        parametros = entrada.get("parametros", {})
        if not isinstance(parametros, dict) or CAMPOS_RESERVADOS.intersection(parametros):
            raise ValueError(f"{archivo.name}: parametros debe ser un mapa sin campos reservados de chat.")
        if not all(isinstance(clave, str) for clave in parametros):
            raise ValueError(f"{archivo.name}: las claves de parametros deben ser textos.")
        parametros = parametros.copy()
        forzar = parametros.pop("forzar", False)
        if not isinstance(forzar, bool):
            raise ValueError(f"{archivo.name}: parametros.forzar debe ser booleano.")
        forzar_config = entrada.get("forzar_parametros", forzar)
        if not isinstance(forzar_config, bool):
            raise ValueError(f"{archivo.name}: forzar_parametros debe ser booleano.")
        perfil = entrada.get("perfil_prompt")
        if perfil is not None and perfil not in ("desarrollo", "trabajo"):
            raise ValueError(f"{archivo.name}: perfil_prompt debe ser desarrollo o trabajo.")
        prompt = entrada.get("system_prompt")
        if prompt is not None and (
            not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 20000
        ):
            raise ValueError(f"{archivo.name}: system_prompt debe tener de 1 a 20000 caracteres.")
        skills = entrada.get("skills", [])
        if isinstance(skills, str):
            skills = [skills]
        if (
            not isinstance(skills, list) or len(skills) > 20
            or any(
                not isinstance(skill, str) or not skill.strip()
                or skill != skill.strip() or len(skill) > 64
                for skill in skills
            )
            or len(set(skills)) != len(skills)
        ):
            raise ValueError(f"{archivo.name}: skills debe ser una lista de ids distintos.")
        if "max_tokens" in parametros and (
            type(parametros["max_tokens"]) is not int or parametros["max_tokens"] < 1
        ):
            raise ValueError(f"{archivo.name}: parametros.max_tokens debe ser un entero positivo.")
        try:
            # Los parámetros viajan como JSON a llama-server: se rechaza lo que no lo sea
            # (por ejemplo fechas o NaN, que YAML interpreta como valores propios).
            json.dumps(parametros, allow_nan=False)
        except (TypeError, ValueError) as fallo:
            raise ValueError(f"{archivo.name}: parametros debe contener valores JSON válidos.") from fallo
        modelo = _ruta(entrada.get("modelo"), "modelo", directorio_modelos)
        # El .gguf es opcional en el YAML.
        if not modelo.name.lower().endswith(".gguf"):
            modelo = modelo.with_name(modelo.name + ".gguf")
        agentes.append(Agente(
            id=identificador,
            modelo=modelo,
            parametros=parametros,
            motor=_motor(entrada.get("motor"), archivo.name),
            nombre=entrada.get("nombre"),
            descripcion=entrada.get("descripcion"),
            perfil_prompt=perfil,
            system_prompt=prompt,
            forzar_parametros=forzar_config,
            skills=tuple(skills),
        ))

    runtime = config.LLAMA_ROCM_RUNTIME_DIR
    if runtime is not None:
        runtime = _ruta(runtime, "LLAMA_ROCM_RUNTIME_DIR", config.RAIZ)
        if not runtime.is_dir():
            raise ValueError(f"No existe LLAMA_ROCM_RUNTIME_DIR: {runtime}")

    minutos = config.INFERENCIA_TIMEOUT_MINUTOS
    if type(minutos) is not int or minutos < 0:
        raise ValueError("INFERENCIA_TIMEOUT_MINUTOS debe ser un entero >= 0.")
    log_max_bytes = config.LOG_MAX_BYTES
    if type(log_max_bytes) is not int or log_max_bytes < 1:
        raise ValueError("LOG_MAX_BYTES debe ser un entero positivo.")
    cache_modelos = config.MODELOS_CACHE_SEGUNDOS
    if isinstance(cache_modelos, bool) or not isinstance(cache_modelos, (int, float)) or cache_modelos < 0:
        raise ValueError("MODELOS_CACHE_SEGUNDOS debe ser un número >= 0.")
    if type(config.COMPACTACION_UMBRAL) is not int or not 1 <= config.COMPACTACION_UMBRAL <= 100:
        raise ValueError("COMPACTACION_UMBRAL debe ser un entero entre 1 y 100.")

    return ConfiguracionChat(
        ejecutable=_ruta(config.LLAMA_SERVER_PATH, "LLAMA_SERVER_PATH", config.RAIZ),
        puerto=puerto,
        espera_inicio=espera,
        agentes=tuple(agentes),
        rocm_runtime_dir=runtime,
        timeout_inactividad=minutos * 60 if minutos else None,
        directorio_logs=_ruta(config.LOG_DIR, "LOG_DIR", config.RAIZ),
        log_max_bytes=log_max_bytes,
        directorio_modelos=directorio_modelos,
        cache_modelos_segundos=float(cache_modelos),
    )
