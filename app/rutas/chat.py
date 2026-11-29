import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, Response

from app.nucleo.config import LLAMA_URL
from app.nucleo.seguridad import verificar_clave
from app.servicios.coordinador import Coordinador
from app.servicios.motor_inferencia import motor
from app.servicios.payload import construir_payload
from app.servicios.registro_agentes import obtener_agente

router = APIRouter(dependencies=[Depends(verificar_clave)])
coordinador = Coordinador(motor)


@router.post("/v1/chat/completions")
async def completar_chat(request: Request, solicitud: dict):
    agente = obtener_agente(solicitud.get("model") or "")
    if agente is None:
        raise HTTPException(status_code=404, detail="No existe el agente.")
    if not solicitud.get("messages"):
        raise HTTPException(status_code=400, detail="Faltan los mensajes.")
    if solicitud.get("stream"):
        raise HTTPException(status_code=501, detail="Streaming: todavía no.")

    payload = construir_payload(agente, solicitud)

    # Desde acá hay que llamar SIEMPRE a coordinador.liberar().
    await coordinador.preparar(agente, reservar=True)
    try:
        respuesta = await request.app.state.http.post(
            f"{LLAMA_URL}/v1/chat/completions", json=payload,
        )
    except httpx.RequestError as error:
        raise HTTPException(status_code=503, detail=f"No se pudo conectar con llama.cpp: {error}")
    finally:
        await coordinador.liberar()

    return Response(
        content=respuesta.content,
        status_code=respuesta.status_code,
        media_type="application/json",
    )