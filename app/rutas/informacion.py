from fastapi import APIRouter, Depends

from app.nucleo.seguridad import verificar_clave
from app.servicios.registro_agentes import listar_agentes

router = APIRouter()
PROTEGIDO = [Depends(verificar_clave)]


@router.get("/health")
def salud():
    return {"status": "ok"}


@router.get("/agents", dependencies=PROTEGIDO)
def obtener_agentes():
    agentes = listar_agentes()
    return {"total": len(agentes), "agentes": agentes}


@router.get("/v1/models", dependencies=PROTEGIDO)
def listar_modelos_api():
    contexto = lambda a: a["motor"]["ctx_size"] // a["motor"]["parallel"]
    return {"object": "list", "data": [
        {
            "id": a["id"], "object": "model", "created": 0,
            "owned_by": "servidor-agente-local",
            "context_length": contexto(a), "max_model_len": contexto(a),
            "max_tokens": a["parametros"]["max_tokens"],
        }
        for a in listar_agentes()
    ]}