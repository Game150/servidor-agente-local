import secrets

from fastapi import Header, HTTPException

from app.nucleo.config import API_KEY


async def verificar_clave(authorization: str | None = Header(default=None)):
    """Si API_KEY está definida, exige `Authorization: Bearer <clave>`."""
    if not API_KEY:
        return
    esperado = f"Bearer {API_KEY}".encode()
    recibido = (authorization or "").encode()
    if not secrets.compare_digest(recibido, esperado):
        raise HTTPException(status_code=401, detail="API key inválida o ausente.")