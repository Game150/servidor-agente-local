# app/nucleo/config.py
"""Configuración general del servidor.

Son constantes de Python: se editan aquí y se aplican reiniciando el API.
`cargar_configuracion()` (app/servicios/configuracion_chat.py) las valida y las
combina con los agentes definidos en YAML dentro de `AGENTES_DIR`.

Las rutas relativas se resuelven desde la raíz del proyecto (`RAIZ`).
"""
import os
import platform
from pathlib import Path


# Raíz del proyecto: dos niveles por encima de este archivo (app/nucleo/config.py).
RAIZ = Path(__file__).resolve().parents[2]

# --- llama.cpp ----------------------------------------------------------------
if platform.system() == "Windows":
    LLAMA_SERVER_PATH = RAIZ / "llama-b12648-bin-win-rocm-10.0-x64" / "llama-server.exe"
    MODELOS_DIR = Path("M:/LLMs")
else:
    LLAMA_SERVER_PATH = RAIZ / "llama-b13056-bin-ubuntu-cuda-12.8-x64" / "llama-server"
    MODELOS_DIR = Path("/home/game150/LLMs")
# Se agrega al PATH solo del proceso llama-server; usar None si no se necesita ROCm.
#LLAMA_ROCM_RUNTIME_DIR: Path | None = Path(r"C:\AI\therock-dist-windows-gfx103X-all-10.1.0a20260822\bin")
LLAMA_ROCM_RUNTIME_DIR: Path | None = None
# Carpeta con los modelos GGUF (se buscan también en sus subcarpetas).
# Tamaño máximo para una descarga iniciada por la API.
MODELOS_MAX_DESCARGA_BYTES = 100 * 1024**3
# Un archivo .yaml por agente: id, modelo, parámetros de generación y opciones del motor.
AGENTES_DIR = RAIZ / "config" / "agentes"
# Puerto local en el que el API levanta su propio llama-server (solo 127.0.0.1).
LLAMA_PUERTO = 8080
# Segundos máximos que se espera a que el modelo termine de cargar.
ESPERA_INICIO = 180

# Segundos que se recuerda el listado de GGUF; evita recorrer la carpeta en cada consulta.
MODELOS_CACHE_SEGUNDOS = 30

# Minutos sin recibir datos de llama-server antes de abortar la respuesta (0 = sin límite).
# No limita la duración total de una respuesta que sigue recibiendo datos.
INFERENCIA_TIMEOUT_MINUTOS = 0

# Umbral de ocupación estimada del contexto que dispara compactación solicitada.
COMPACTACION_UMBRAL = 75

# La salida completa de llama-server se guarda aquí; al superar el tamaño se rota a .1.
LOG_DIR = RAIZ / "logs"
LOG_MAX_BYTES = 5 * 1024 * 1024

# Base local para datos persistentes de la aplicación (por ejemplo, recuerdos).
DATA_DIR = RAIZ / "data"

# Servidores MCP confiables registrados por el administrador en YAML.
MCP_CONFIG_PATH = RAIZ / "config" / "mcp.yaml"

# Skills declarativas del agente; no se ejecuta código arbitrario desde sus archivos.
SKILLS_DIR = RAIZ / "config" / "skills"

# Raíces de trabajo permitidas para las herramientas de archivos de skills.
WORKSPACES_CONFIG_PATH = RAIZ / "config" / "workspaces.yaml"

# Si se define, todas las rutas salvo "/" y "/health" exigen `Authorization: Bearer <clave>`.
# Se lee del entorno para no guardar la clave en el repositorio.
API_KEY: str | None = os.environ.get("API_KEY", "").strip() or None

# Límite del cuerpo HTTP en bytes; debe ser un entero positivo.
MAX_CUERPO_BYTES = int(os.environ.get("MAX_CUERPO_BYTES", "10485760"))
if MAX_CUERPO_BYTES < 1:
    raise ValueError("MAX_CUERPO_BYTES debe ser un entero positivo.")
