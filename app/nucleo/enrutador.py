# app/nucleo/enrutador.py
"""Enrutador mínimo: asocia (método, camino) con funciones manejadoras.

Uso en un módulo de rutas:

    router = Enrutador()

    @router.get("/agents/{id}")
    async def un_agente(solicitud):
        ...                       # solicitud.parametros["id"]
        return 200, {"clave": "valor"}

Un manejador recibe una `Solicitud` y devuelve `(estado, datos)` para responder
JSON, o una `RespuestaStreaming` para responder un flujo SSE.
"""
import json
import re


class Solicitud:
    """Datos de la solicitud HTTP que reciben los manejadores."""

    def __init__(self, scope, receive, parametros):
        self.scope = scope
        self._receive = receive
        self.parametros = parametros          # {"id": "..."} para rutas como /agents/{id}
        self.metodo = scope["method"]

    async def json(self):
        """Lee el cuerpo completo y lo decodifica; un cuerpo vacío equivale a `{}`.

        Lanza `json.JSONDecodeError` o `UnicodeDecodeError` si el cuerpo es inválido;
        `Aplicacion` los convierte en un error 400.
        """
        cuerpo = b""
        while True:
            mensaje = await self._receive()
            cuerpo += mensaje.get("body", b"")
            if not mensaje.get("more_body"):
                break
        return json.loads(cuerpo) if cuerpo else {}


class Enrutador:
    """Tabla de rutas registradas con decoradores."""

    def __init__(self):
        self._rutas = []                      # (patrón, método, manejador)

    def ruta(self, camino, metodo):
        """Decorador general. `{nombre}` en el camino captura un segmento (sin `/`)."""
        patron = re.compile("^" + re.sub(r"\{(\w+)\}", r"(?P<\1>[^/]+)", camino) + "$")
        def registrar(manejador):
            self._rutas.append((patron, metodo.upper(), manejador))
            return manejador
        return registrar

    def get(self, camino):
        return self.ruta(camino, "GET")

    def post(self, camino):
        return self.ruta(camino, "POST")

    def patch(self, camino):
        return self.ruta(camino, "PATCH")

    def delete(self, camino):
        return self.ruta(camino, "DELETE")

    def incluir(self, otro):
        """Agrega las rutas de otro enrutador (así `main.py` une todos los módulos)."""
        self._rutas.extend(otro._rutas)

    def resolver(self, camino, metodo):
        """Devuelve (manejador, parámetros, métodos permitidos en esa ruta).

        Si el camino existe pero no con ese método, el manejador es None y la
        lista de permitidos no está vacía (permite responder 405 con `Allow`).
        Si el camino no existe, ambos vienen vacíos (404).
        """
        permitidos = []
        for patron, m, manejador in self._rutas:
            coincide = patron.match(camino)
            if not coincide:
                continue
            if m == metodo:
                return manejador, coincide.groupdict(), permitidos
            permitidos.append(m)
        return None, None, permitidos