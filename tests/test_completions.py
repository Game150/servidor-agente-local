import asyncio
import json
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx

from app.main import app
from app.servicios.configuracion_chat import Agente, ConfiguracionChat


class CompletionsTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        agente = Agente("agente", Path("modelo.gguf"), {"max_tokens": 64})
        self.config = ConfiguracionChat(Path("llama-server.exe"), 8080, 5, (agente,))

    async def solicitud(self, cuerpo, respuesta):
        entrada = asyncio.Queue()
        entrada.put_nowait({
            "type": "http.request", "body": json.dumps(cuerpo).encode(),
        })
        enviados = []

        async def send(mensaje):
            enviados.append(mensaje)

        motor = AsyncMock()
        motor.liberar = AsyncMock()
        motor.enviar.return_value = respuesta
        with patch("app.servicios.completions.motor", motor), patch(
            "app.servicios.agentes.cargar_configuracion", return_value=self.config,
        ), self.assertLogs("servidor", level="INFO"):
            await app.manejar_http(
                {"path": "/v1/completions", "method": "POST"}, entrada.get, send,
            )
        return enviados, motor

    async def test_respuesta_openai_y_parametros(self):
        respuesta = httpx.Response(200, json={
            "id": "cmpl-1", "object": "text_completion", "choices": [{"text": " mundo"}],
        })
        enviados, motor = await self.solicitud({
            "model": "agente", "prompt": "hola", "temperature": 0.6,
            "max_completion_tokens": 20,
        }, respuesta)
        self.assertEqual(enviados[0]["status"], 200)
        payload = motor.enviar.await_args.args[1]
        self.assertEqual(payload["prompt"], "hola")
        self.assertEqual(payload["temperature"], 0.6)
        self.assertEqual(payload["max_tokens"], 20)
        self.assertEqual(motor.enviar.await_args.kwargs["endpoint"], "completions")
        motor.liberar.assert_awaited_once()

    async def test_streaming_reenvia_sse_y_libera_motor(self):
        eventos = b'data: {"choices":[{"text":"hola"}]}\n\ndata: [DONE]\n\n'
        respuesta = httpx.Response(
            200, headers={"content-type": "text/event-stream"}, content=eventos,
        )
        enviados, motor = await self.solicitud({
            "model": "agente", "prompt": ["uno", "dos"], "stream": True,
        }, respuesta)
        self.assertEqual(enviados[0]["status"], 200)
        self.assertEqual(b"".join(item.get("body", b"") for item in enviados), eventos)
        motor.liberar.assert_awaited_once()

    async def test_prompt_invalido_no_reserva_motor(self):
        entrada = asyncio.Queue()
        entrada.put_nowait({"type": "http.request", "body": b'{"model":"agente","prompt":[]}'} )
        enviados = []
        async def send(mensaje):
            enviados.append(mensaje)
        motor = AsyncMock()
        with patch("app.servicios.completions.motor", motor):
            await app.manejar_http(
                {"path": "/v1/completions", "method": "POST"}, entrada.get, send,
            )
        self.assertEqual(enviados[0]["status"], 400)
        motor.reservar.assert_not_awaited()
