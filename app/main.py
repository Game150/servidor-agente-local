"""Punto de entrada de la aplicación ASGI.

Este módulo solo ensambla piezas: registra las rutas de `app/rutas/` en un
enrutador y lo conecta con `Aplicacion`, que se encarga del protocolo HTTP.
La lógica de negocio vive en `app/servicios/`.

Se inicia con:  granian --interface asgi --workers 1 app.main:app
(un solo worker, porque el motor de inferencia es un proceso único compartido).
"""
from app.nucleo import config
from app.nucleo.aplicacion import Aplicacion
from app.nucleo.enrutador import Enrutador
from app.nucleo.registro import configurar_logging, logger
from app.rutas import (
    agente, chat, completions, embeddings, mcp, memoria,
    modelos, salud, sesiones, sistema, skills,
)
from app.servicios.motor_chat import motor
from app.servicios.mcp import gestor as gestor_mcp


# Cada módulo de rutas tiene su propio `router`; aquí se unen en uno solo.
enrutador = Enrutador()
for modulo in (agente, chat, completions, embeddings, mcp, memoria,
               modelos, salud, sesiones, sistema, skills):
    enrutador.incluir(modulo.router)


def iniciar():
    """Se ejecuta una vez cuando el servidor arranca (evento `lifespan.startup`)."""
    configurar_logging()
    logger.info(
        "Servidor iniciado. API key: %s.", "requerida" if config.API_KEY else "no configurada",
    )


# `motor.cerrar` se llama al apagar el servidor para detener llama-server.
async def cerrar():
    """Detiene los procesos de inferencia y los servidores MCP conectados."""
    try:
        await gestor_mcp.cerrar()
    finally:
        await motor.cerrar()


app = Aplicacion(enrutador, cerrar, al_iniciar=iniciar, clave_api=config.API_KEY)
