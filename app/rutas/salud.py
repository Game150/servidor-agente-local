# app/rutas/salud.py
"""Rutas públicas para comprobar que la API responde (no exigen API key)."""
from app.nucleo.enrutador import Enrutador

router = Enrutador()


@router.get("/")
async def inicio(solicitud):
    """Identifica la aplicación; útil para comprobar que se está llamando al servidor correcto."""
    return 200, {"estado": "online", "aplicacion": "Servidor Agente Local"}


@router.get("/health")
async def salud(solicitud):
    # Solo indica que la API responde; no comprueba que haya un modelo cargado.
    return 200, {"status": "ok"}