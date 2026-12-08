"""Cliente HTTP y contrato SSE del CLI."""

import json
from dataclasses import dataclass

import httpx


class ErrorCLI(Exception):
    """Error legible del cliente CLI o de su contrato con la API."""


class ErrorAutenticacion(ErrorCLI):
    """La API rechazó o requiere una clave."""


@dataclass(frozen=True)
class EventoSSE:
    nombre: str
    datos: str


@dataclass(frozen=True)
class ResultadoFlujo:
    texto: str
    mensajes_compactados: list[dict] | None
    uso: dict | None
    motivo_fin: str | None


def iterar_eventos_sse(lineas):
    """Agrupa líneas SSE en eventos, respetando varios campos data."""
    nombre = "message"
    datos = []
    for linea in lineas:
        if not linea:
            if datos:
                yield EventoSSE(nombre, "\n".join(datos))
            nombre = "message"
            datos = []
            continue
        if linea.startswith(":"):
            continue
        campo, separador, valor = linea.partition(":")
        if separador and valor.startswith(" "):
            valor = valor[1:]
        if campo == "event":
            nombre = valor or "message"
        elif campo == "data":
            datos.append(valor)
    if datos:
        yield EventoSSE(nombre, "\n".join(datos))


def construir_solicitud(agente, mensajes, skills=None, workspace_id=None, compactar=False, modo=None):
    """Construye la solicitud compatible con el contrato de chat de la API."""
    cuerpo = {
        "model": agente,
        "messages": [dict(mensaje) for mensaje in mensajes],
        "stream": True,
        "stream_options": {"include_usage": True},
    }
    if skills is not None:
        cuerpo["skills"] = list(skills)
    if workspace_id is not None:
        cuerpo["workspace_id"] = workspace_id
    if compactar:
        cuerpo["compactar_contexto"] = True
    if modo is not None:
        cuerpo["modo"] = modo
    return cuerpo


class _EstadoFlujo:
    def __init__(self, al_recibir_texto):
        self.al_recibir_texto = al_recibir_texto
        self.texto = []
        self.mensajes_compactados = None
        self.uso = None
        self.motivo_fin = None

    def procesar(self, evento):
        if evento.datos == "[DONE]":
            return True
        try:
            datos = json.loads(evento.datos)
        except json.JSONDecodeError as error:
            raise ErrorCLI("La API envió un evento SSE inválido.") from error
        if not isinstance(datos, dict):
            raise ErrorCLI("La API envió un evento SSE inválido.")
        if "error" in datos:
            detalle = datos["error"]
            if isinstance(detalle, dict):
                detalle = detalle.get("message", "Error de la API.")
            raise ErrorCLI(f"Error de la API: {detalle}")
        if evento.nombre == "contexto_compactado":
            historial = datos.get("messages")
            if not isinstance(historial, list) or not all(isinstance(m, dict) for m in historial):
                raise ErrorCLI("La API devolvió un historial compactado inválido.")
            self.mensajes_compactados = historial
        else:
            self._procesar_eleccion(datos)
        return False

    def _procesar_eleccion(self, datos):
        if isinstance(datos.get("usage"), dict):
            self.uso = datos["usage"]
        elecciones = datos.get("choices")
        if elecciones == [] or (elecciones is None and isinstance(datos.get("usage"), dict)):
            return
        if not isinstance(elecciones, list) or not elecciones or not isinstance(elecciones[0], dict):
            raise ErrorCLI("La API envió un evento SSE sin choices válidas.")
        eleccion = elecciones[0]
        delta = eleccion.get("delta")
        if not isinstance(delta, dict):
            raise ErrorCLI("La API envió un delta SSE inválido.")
        if delta.get("tool_calls"):
            raise ErrorCLI("La API devolvió llamadas de herramientas externas; el CLI no las ejecuta.")
        fragmento = delta.get("content")
        if fragmento is not None:
            if not isinstance(fragmento, str):
                raise ErrorCLI("La API envió contenido SSE inválido.")
            self.texto.append(fragmento)
            self.al_recibir_texto(fragmento)
        motivo = eleccion.get("finish_reason")
        if motivo is not None:
            if not isinstance(motivo, str):
                raise ErrorCLI("La API envió un motivo de finalización inválido.")
            self.motivo_fin = motivo

    def resultado(self):
        return ResultadoFlujo("".join(self.texto), self.mensajes_compactados, self.uso, self.motivo_fin)


class ClienteAPI:
    """Cliente HTTP de solo chat; nunca inicia ni detiene el motor."""

    def __init__(self, base_url, api_key=None, transport=None):
        try:
            url = httpx.URL(base_url)
        except (TypeError, ValueError) as error:
            raise ErrorCLI("La URL del servidor no es válida.") from error
        if (
            url.scheme not in ("http", "https") or not url.host or url.query or url.fragment
            or url.username or url.password
        ):
            raise ErrorCLI("La URL debe ser HTTP(S), sin credenciales, query ni fragmento.")
        self.base_url = str(url).rstrip("/")
        if api_key and any(not 32 <= ord(caracter) <= 126 for caracter in api_key):
            raise ErrorAutenticacion("La API key debe contener solo caracteres ASCII imprimibles.")
        cabeceras = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self._http = httpx.Client(
            headers=cabeceras,
            timeout=httpx.Timeout(None, connect=5.0),
            transport=transport,
        )

    def __enter__(self):
        return self

    def __exit__(self, tipo, valor, traza):
        self.close()

    def close(self):
        self._http.close()

    def obtener_json(self, ruta):
        return self._solicitar_json("GET", ruta)

    def enviar_json(self, ruta, cuerpo):
        return self._solicitar_json("POST", ruta, cuerpo)

    def eliminar_json(self, ruta):
        return self._solicitar_json("DELETE", ruta)

    def _solicitar_json(self, metodo, ruta, cuerpo=None):
        try:
            respuesta = self._http.request(
                metodo, self.base_url + ruta, json=cuerpo,
                timeout=None if metodo == "POST" and ruta.endswith(("/turn", "/approval")) else 5.0,
            )
            respuesta.raise_for_status()
            datos = respuesta.json()
        except httpx.HTTPStatusError as error:
            if error.response.status_code == 401:
                raise ErrorAutenticacion(self._detalle_error(error.response)) from error
            raise ErrorCLI(self._detalle_error(error.response)) from error
        except httpx.RequestError as error:
            raise ErrorCLI(f"No se pudo conectar con {self.base_url}: {error}") from error
        except ValueError as error:
            raise ErrorCLI("La API devolvió una respuesta JSON inválida.") from error
        if not isinstance(datos, dict):
            raise ErrorCLI("La API devolvió una respuesta JSON inválida.")
        return datos

    def completar_stream(self, cuerpo, al_recibir_texto):
        """Consume SSE de chat y devuelve solo el estado final validado."""
        try:
            with self._http.stream(
                "POST", self.base_url + "/v1/chat/completions", json=cuerpo,
            ) as respuesta:
                if respuesta.status_code >= 300:
                    respuesta.read()
                    raise ErrorCLI(self._detalle_error(respuesta))
                if "text/event-stream" not in respuesta.headers.get("content-type", "").lower():
                    raise ErrorCLI("La API no devolvió un flujo SSE.")
                estado = _EstadoFlujo(al_recibir_texto)
                for evento in iterar_eventos_sse(respuesta.iter_lines()):
                    if estado.procesar(evento):
                        return estado.resultado()
                raise ErrorCLI("La API cerró el flujo SSE antes de [DONE].")
        except httpx.HTTPError as error:
            raise ErrorCLI(f"Error de conexión durante el chat: {error}") from error

    @staticmethod
    def _detalle_error(respuesta):
        if 300 <= respuesta.status_code < 400:
            destino = respuesta.headers.get("location")
            if destino:
                return f"Error HTTP {respuesta.status_code}: el servidor redirige a {destino}. Usa esa URL."
            return f"Error HTTP {respuesta.status_code}: el servidor redirige sin indicar Location; revisa la URL."
        try:
            datos = respuesta.json()
        except ValueError:
            return f"Error HTTP {respuesta.status_code}: {respuesta.text[:300]}"
        error = datos.get("error") if isinstance(datos, dict) else None
        if isinstance(error, dict) and isinstance(error.get("message"), str):
            detalle = error["message"]
        elif isinstance(error, str):
            detalle = error
        else:
            detalle = f"Error HTTP {respuesta.status_code}."
        return f"Error HTTP {respuesta.status_code}: {detalle}"
