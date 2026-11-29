import asyncio
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI

from app.nucleo.config import INFERENCE_TIMEOUT_MINUTES
from app.rutas import chat, informacion
from app.servicios.motor_inferencia import motor


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.http = httpx.AsyncClient(
        timeout=httpx.Timeout(
            None, connect=5.0,
            read=INFERENCE_TIMEOUT_MINUTES * 60 if INFERENCE_TIMEOUT_MINUTES else None,
        ),
        trust_env=False,
    )
    try:
        yield
    finally:
        await app.state.http.aclose()
        await asyncio.to_thread(motor.detener)


app = FastAPI(title="Servidor Agente Local", version="0.3.0", lifespan=lifespan)
app.include_router(informacion.router)
app.include_router(chat.router)