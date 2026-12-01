"""Seguimiento de los tokens de una respuesta de chat.

llama-server informa el uso de tokens de dos maneras, y este módulo acepta ambas:

- `usage`: formato OpenAI (`prompt_tokens`, `completion_tokens` y, según la
  versión, `prompt_tokens_details.cached_tokens`).
- `timings`: formato propio de llama.cpp (`prompt_n`, `cache_n`, `predicted_n`).

Si un dato no está disponible se informa como "no disponible"; nunca se estima.
"""
import json

from app.nucleo.registro import logger, segundos_transcurridos


class MetricasChat:
    """Observa los eventos SSE sin modificar los bytes enviados al cliente.

    Uso: `observar()` con cada fragmento recibido, `terminar()` al acabar el flujo
    y `registrar()` para escribir la línea de tokens en el log. En respuestas sin
    streaming se usa `actualizar()` directamente con el JSON completo.
    """

    # Límite de memoria para un único evento SSE (protege ante datos anómalos).
    LIMITE_EVENTO_BYTES = 1024 * 1024

    def __init__(self):
        self.uso = {}
        self.tiempos = {}
        self._pendiente = b""      # bytes recibidos que todavía no forman una línea completa
        self._datos = []           # líneas `data:` del evento en curso
        self._deshabilitada = False
        self.completada = False    # True al recibir `data: [DONE]`

    def observar(self, fragmento: bytes):
        """Procesa un fragmento del flujo; los eventos pueden llegar cortados en cualquier punto."""
        if self._deshabilitada:
            return
        self._pendiente += fragmento
        while b"\n" in self._pendiente:
            linea, self._pendiente = self._pendiente.split(b"\n", 1)
            linea = linea.removesuffix(b"\r")
            if not linea:
                # Una línea vacía cierra el evento en SSE.
                self._procesar_evento()
            elif linea.startswith(b"data:"):
                dato = linea[5:]
                self._datos.append(dato[1:] if dato.startswith(b" ") else dato)
        if len(self._pendiente) + sum(map(len, self._datos)) > self.LIMITE_EVENTO_BYTES:
            logger.warning("Evento SSE demasiado grande; métricas del flujo no disponibles.")
            self._deshabilitada = True
            self._pendiente = b""
            self._datos.clear()

    def terminar(self):
        """Avisa si el flujo terminó de forma anormal."""
        if self._pendiente or self._datos:
            logger.warning("llama-server terminó con un evento SSE incompleto.")
        if not self.completada:
            logger.warning("El flujo de llama-server terminó sin [DONE].")

    def _procesar_evento(self):
        if not self._datos:
            return
        contenido = b"\n".join(self._datos)
        self._datos.clear()
        if contenido == b"[DONE]":
            self.completada = True
            return
        try:
            datos = json.loads(contenido)
        except (json.JSONDecodeError, UnicodeDecodeError):
            logger.warning("llama-server envió un evento SSE con JSON inválido.")
            return
        if isinstance(datos, dict):
            self.actualizar(datos)

    def actualizar(self, datos):
        """Toma `usage` y `timings` de un objeto JSON (evento o respuesta completa)."""
        if isinstance(datos.get("usage"), dict):
            self.uso.update(datos["usage"])
        if isinstance(datos.get("timings"), dict):
            self.tiempos.update(datos["timings"])

    def registrar(self, agente: str):
        """Escribe en el log los tokens de entrada, salida y reutilizados de la caché."""
        def entero(valor):
            return valor if type(valor) is int and valor >= 0 else None

        entrada = entero(self.uso.get("prompt_tokens"))
        salida = entero(self.uso.get("completion_tokens"))
        detalles = self.uso.get("prompt_tokens_details")
        cache = entero(detalles.get("cached_tokens")) if isinstance(detalles, dict) else None
        if cache is None:
            cache = entero(self.tiempos.get("cache_n"))
        # Entrada total = tokens reutilizados de la caché + tokens nuevos procesados.
        nuevos = entero(self.tiempos.get("prompt_n"))
        if entrada is None and cache is not None and nuevos is not None:
            entrada = cache + nuevos
        if salida is None:
            salida = entero(self.tiempos.get("predicted_n"))
        valor = lambda numero: numero if numero is not None else "no disponible"
        segundos = segundos_transcurridos()
        logger.info(
            "Tokens agente=%s entrada=%s salida=%s cache=%s duracion=%s",
            agente, valor(entrada), valor(salida), valor(cache),
            f"{segundos:.1f} s" if segundos is not None else "no disponible",
        )
        if entrada is None or salida is None or cache is None:
            logger.warning("llama-server no informó todas las métricas de tokens para agente=%s.", agente)
