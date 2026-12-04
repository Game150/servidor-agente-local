import asyncio
import copy
import json
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx

from app.main import app
from app.servicios.configuracion_chat import Agente, ConfiguracionChat


class ChatCoberturaTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        agente = Agente("agente", Path("modelo.gguf"), {})
        self.catalogo = ConfiguracionChat(Path("llama-server"), 8080, 5, (agente,))

    async def test_errores_del_flujo_terminan_con_done_y_liberan(self):
        for excepcion, estado in ((httpx.ReadTimeout("timeout"), 504), (httpx.ReadError("corte"), 503)):
            with self.subTest(estado=estado):
                class Flujo(httpx.AsyncByteStream):
                    async def __aiter__(self):
                        yield b'data: {"choices":[]}\n\n'
                        raise excepcion

                respuesta = httpx.Response(
                    200, headers={"content-type": "text/event-stream"}, stream=Flujo(),
                )
                motor = AsyncMock()
                motor.enviar.return_value = respuesta
                entrada = asyncio.Queue()
                entrada.put_nowait({"type": "http.request", "body": json.dumps({
                    "model": "agente", "messages": [{"role": "user", "content": "hola"}], "stream": True,
                }).encode()})
                enviados = []
                with patch("app.servicios.chat.motor", motor), patch(
                    "app.servicios.agentes.cargar_configuracion", return_value=self.catalogo,
                ):
                    await app.manejar_http(
                        {"path": "/v1/chat/completions", "method": "POST"},
                        entrada.get, AsyncMock(side_effect=enviados.append),
                    )
                fragmentos = [mensaje["body"] for mensaje in enviados[1:] if mensaje["body"]]
                self.assertEqual(fragmentos[-1], b"data: [DONE]\n\n")
                self.assertEqual(json.loads(fragmentos[-2][6:])["error"]["code"], estado)
                self.assertTrue(respuesta.is_closed)
                motor.liberar.assert_awaited_once()

    async def test_cancelacion_de_tarea_cierra_respuesta_y_reserva(self):
        esperando = asyncio.Event()

        class Flujo(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield b"data: primero\n\n"
                esperando.set()
                await asyncio.Event().wait()

        respuesta = httpx.Response(
            200, headers={"content-type": "text/event-stream"}, stream=Flujo(),
        )
        motor = AsyncMock()
        motor.enviar.return_value = respuesta
        entrada = asyncio.Queue()
        entrada.put_nowait({"type": "http.request", "body": json.dumps({
            "model": "agente", "messages": [{}], "stream": True,
        }).encode()})
        with patch("app.servicios.chat.motor", motor), patch(
            "app.servicios.agentes.cargar_configuracion", return_value=self.catalogo,
        ):
            tarea = asyncio.create_task(app.manejar_http(
                {"path": "/v1/chat/completions", "method": "POST"}, entrada.get, AsyncMock(),
            ))
            await asyncio.wait_for(esperando.wait(), 5)
            tarea.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await tarea
        self.assertTrue(respuesta.is_closed)
        motor.liberar.assert_awaited_once()

    async def test_mensajes_con_imagen_se_reenvian_sin_modificar(self):
        mensajes = [{
            "role": "user", "content": [
                {"type": "text", "text": "¿Qué hay?"},
                {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}},
            ],
        }]
        original = copy.deepcopy(mensajes)
        entrada = asyncio.Queue()
        entrada.put_nowait({"type": "http.request", "body": json.dumps({
            "model": "agente", "messages": mensajes,
        }).encode()})
        motor = AsyncMock()
        motor.enviar.return_value = httpx.Response(200, json={"choices": []})
        enviados = []
        with patch("app.servicios.chat.motor", motor), patch(
            "app.servicios.agentes.cargar_configuracion", return_value=self.catalogo,
        ):
            await app.manejar_http(
                {"path": "/v1/chat/completions", "method": "POST"},
                entrada.get, AsyncMock(side_effect=enviados.append),
            )
        self.assertEqual(enviados[0]["status"], 200)
        self.assertEqual(motor.enviar.await_args.args[1]["messages"], original)
        self.assertEqual(mensajes, original)
