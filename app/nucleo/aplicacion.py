# app/nucleo/aplicacion.py
"""Aplicación ASGI: recibe cada solicitud del servidor y la lleva hasta una ruta.

Flujo de una solicitud HTTP (`manejar_http`):

    1. Se asigna un id y se registra el inicio (para los logs).
    2. Se comprueba la API key, si está configurada (`_autorizada`).
    3. El enrutador busca el manejador; si no existe responde 404 o 405.
    4. Se ejecuta el manejador; sus excepciones se convierten en 400 o 500.
    5. Se envía la respuesta: JSON completo o flujo SSE.
    6. Se registra una línea de acceso: método, ruta, estado y duración.

Además atiende el ciclo de vida (`lifespan`): llama a `al_iniciar` al arrancar y
a `cerrar` al apagar, que detiene el proceso de llama-server.
"""
import secrets
from typing import Awaitable, Callable

from app.nucleo.enrutador import CuerpoDemasiadoGrande, Enrutador, ErrorJSONSolicitud, Solicitud
from app.nucleo.errores import cuerpo_error, respuesta_error
from app.nucleo.registro import iniciar_solicitud, logger, segundos_transcurridos
from app.nucleo.respuestas import RespuestaStreaming, enviar_json, enviar_streaming

# Rutas que responden aunque haya una clave configurada.
RUTAS_PUBLICAS = frozenset({"/", "/health"})


class Aplicacion:
    """Conecta el protocolo ASGI con el enrutador, la autenticación y el cierre de recursos.

    Es un objeto invocable: el servidor lo llama como `app(scope, receive, send)`.
    """

    def __init__(
        self,
        enrutador: Enrutador,
        cerrar: Callable[[], Awaitable[None]],
        al_iniciar: Callable[[], None] | None = None,
        clave_api: str | None = None,
    ):
        """
        - `enrutador`: tabla de rutas ya completa.
        - `cerrar`: corrutina que libera recursos al apagar el servidor.
        - `al_iniciar`: función opcional que se ejecuta al arrancar.
        - `clave_api`: si se indica, las rutas no públicas exigen esa clave.
        """
        self.enrutador = enrutador
        self.cerrar = cerrar
        self.al_iniciar = al_iniciar
        self.clave_api = clave_api

    async def manejar_http(self, scope, receive, send):
        """Atiende una solicitud HTTP y deja registrada su línea de acceso."""
        iniciar_solicitud()
        estado = None

        async def enviar(mensaje):
            # Intercepta el estado de la respuesta solo para poder registrarlo.
            nonlocal estado
            if mensaje["type"] == "http.response.start":
                estado = mensaje["status"]
            await send(mensaje)

        try:
            await self._atender(scope, receive, enviar)
        finally:
            logger.info(
                "%s %s -> %s (%.1f s)", scope["method"], scope["path"],
                estado if estado is not None else "sin respuesta",
                segundos_transcurridos() or 0.0,
            )

    def _autorizada(self, scope) -> bool:
        """Con clave configurada exige `Authorization: Bearer <clave>`, salvo en rutas públicas."""
        if not self.clave_api or scope["path"] in RUTAS_PUBLICAS:
            return True
        esperado = f"Bearer {self.clave_api}".encode()
        # ASGI entrega los nombres de cabecera en minúsculas y como bytes.
        for nombre, valor in scope.get("headers", []):
            if nombre == b"authorization":
                # compare_digest evita filtrar la clave midiendo el tiempo de respuesta.
                return secrets.compare_digest(valor, esperado)
        return False

    async def _atender(self, scope, receive, send):
        """Pasos 2 a 5 del flujo descrito al inicio del módulo."""
        if not self._autorizada(scope):
            logger.warning("Solicitud rechazada: API key inválida o ausente.")
            return await enviar_json(
                send, 401, cuerpo_error(401, "API key inválida o ausente."),
                [(b"www-authenticate", b"Bearer")],
            )
        manejador, parametros, permitidos = self.enrutador.resolver(scope["path"], scope["method"])
        if manejador is None and permitidos:
            return await enviar_json(
                send, 405, cuerpo_error(405, "Método no permitido"),
                [(b"allow", ", ".join(permitidos).encode())],
            )
        if manejador is None:
            return await enviar_json(send, 404, cuerpo_error(404, "Ruta no encontrada"))
        try:
            respuesta = await manejador(Solicitud(scope, receive, parametros))
        except ErrorJSONSolicitud:
            respuesta = respuesta_error(400, "JSON inválido")
        except CuerpoDemasiadoGrande:
            respuesta = respuesta_error(413, "El cuerpo de la solicitud es demasiado grande.")
        except Exception:
            logger.exception("Error no controlado en %s %s", scope["method"], scope["path"])
            respuesta = respuesta_error(500, "Error interno del servidor.")
        if isinstance(respuesta, RespuestaStreaming):
            # Después de enviar cabeceras, un fallo no puede convertirse en otro HTTP.
            await enviar_streaming(receive, send, respuesta)
        else:
            estado, datos = respuesta
            await enviar_json(send, estado, datos)

    async def manejar_lifespan(self, receive, send):
        """Responde a los eventos de arranque y apagado que envía el servidor ASGI."""
        while True:
            mensaje = await receive()
            if mensaje["type"] == "lifespan.startup":
                if self.al_iniciar is not None:
                    self.al_iniciar()
                await send({"type": "lifespan.startup.complete"})
            elif mensaje["type"] == "lifespan.shutdown":
                await self.cerrar()
                await send({"type": "lifespan.shutdown.complete"})
                return

    async def __call__(self, scope, receive, send):
        """Punto de entrada ASGI: distingue el tipo de conexión."""
        if scope["type"] == "lifespan":
            await self.manejar_lifespan(receive, send)
        elif scope["type"] == "http":
            await self.manejar_http(scope, receive, send)
        elif scope["type"] == "websocket":
            # Esta API no usa WebSocket: se rechaza la conexión.
            await send({"type": "websocket.close"})
