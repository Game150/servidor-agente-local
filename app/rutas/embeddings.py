# app/rutas/embeddings.py
"""POST /v1/embeddings (compatible con OpenAI): convierte textos en vectores numéricos.

PENDIENTE (tarea secundaria a futuro): la ruta está registrada y responde 501.
Requerirá un segundo proceso llama-server con un modelo de embeddings.
"""
from app.nucleo.enrutador import Enrutador
from app.nucleo.errores import pendiente

router = Enrutador()


@router.post("/v1/embeddings")
async def embeddings(solicitud):
    return pendiente("Embeddings")