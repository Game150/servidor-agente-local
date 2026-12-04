import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx

from app.nucleo import config
from app.servicios import chat
from app.servicios.configuracion_chat import Agente, ConfiguracionChat
from app.servicios.metricas_chat import MetricasChat


def llamada(nombre, identificador):
    return {
        "id": identificador, "type": "function",
        "function": {"name": nombre, "arguments": "{}"},
    }


def respuesta_llamadas(llamadas):
    return httpx.Response(200, json={
        "choices": [{
            "finish_reason": "tool_calls",
            "message": {"role": "assistant", "content": None, "tool_calls": llamadas},
        }],
    })


class SkillsChatTests(unittest.IsolatedAsyncioTestCase):
    async def test_solicitud_dataclass_libera_flujo_sin_consumir_aunque_fallen_metricas(self):
        agente = Agente("agente", Path("modelo.gguf"), {})
        catalogo = ConfiguracionChat(Path("llama-server"), 8080, 5, (agente,))
        motor = AsyncMock()
        respuesta = httpx.Response(
            200, headers={"content-type": "text/event-stream"}, stream=httpx.AsyncByteStream(),
        )
        motor.enviar.return_value = respuesta
        solicitud = chat.SolicitudChat("agente", [{"role": "user", "content": "hola"}], True)
        with patch("app.servicios.chat.motor", motor), patch(
            "app.servicios.chat.cargar_catalogo", return_value=catalogo,
        ), patch("app.servicios.chat.MetricasChat.registrar", side_effect=RuntimeError("log")):
            flujo = await chat.completar_chat(solicitud)
            motor.liberar.assert_not_awaited()
            with self.assertRaisesRegex(RuntimeError, "log"):
                await flujo.finalizar()
        self.assertTrue(respuesta.is_closed)
        motor.liberar.assert_awaited_once()

    async def test_n_del_yaml_se_valida_antes_de_reservar(self):
        herramienta = {"type": "function", "function": {"name": "interna"}}
        with tempfile.TemporaryDirectory() as directorio:
            agentes = Path(directorio)
            (agentes / "agente.yaml").write_text(
                "id: agente\nmodelo: modelo\nparametros:\n  n: 2\nskills: [memoria]\n",
                encoding="utf-8",
            )
            motor = AsyncMock()
            with patch.object(config, "AGENTES_DIR", agentes), patch(
                "app.servicios.chat.motor", motor,
            ), patch("app.servicios.chat.servicio_skills.preparar", return_value=("", [herramienta])):
                with self.assertRaises(chat.ErrorChat) as fallo:
                    await chat.completar_chat("agente", [{"role": "user", "content": "hola"}], False)
            self.assertEqual(fallo.exception.estado, 400)
            motor.reservar.assert_not_awaited()

    async def test_lotes_internos_cliente_y_mixtos(self):
        interna = llamada("interna", "i")
        externa = llamada("externa", "e")
        final = {"choices": [{"finish_reason": "stop", "message": {"content": "listo"}}]}
        for clase, llamadas in (
            ("internas", [interna]), ("cliente", [externa]), ("mixtas", [interna, externa]),
        ):
            with self.subTest(clase=clase):
                motor = AsyncMock()
                motor.enviar.side_effect = [respuesta_llamadas(llamadas), httpx.Response(200, json=final)]
                ejecutar = AsyncMock(return_value={"resultado": "ok"})
                payload = {"messages": []}
                with patch("app.servicios.chat.motor", motor), patch(
                    "app.servicios.chat.servicio_skills.obtener",
                    return_value={"herramientas": ["interna"]},
                ), patch("app.servicios.chat.servicio_skills.ejecutar", ejecutar):
                    if clase == "mixtas":
                        with self.assertRaises(chat.ErrorChat) as fallo:
                            await chat._completar_con_herramientas(
                                None, payload, {"interna"}, ["skill"], "agente", MetricasChat(), None,
                            )
                        self.assertEqual(fallo.exception.estado, 502)
                        ejecutar.assert_not_awaited()
                        self.assertEqual(payload["messages"], [])
                        continue
                    _, datos = await chat._completar_con_herramientas(
                        None, payload, {"interna"}, ["skill"], "agente", MetricasChat(), None,
                    )
                if clase == "internas":
                    ejecutar.assert_awaited_once()
                    self.assertEqual(datos, final)
                    self.assertEqual(payload["messages"][-1]["tool_call_id"], "i")
                else:
                    ejecutar.assert_not_awaited()
                    self.assertEqual(datos["choices"][0]["message"]["tool_calls"], [externa])

    async def test_sse_sintetico_indice_y_uso_separado(self):
        datos = {
            "id": "chat-1", "model": "local", "usage": {"total_tokens": 3},
            "choices": [{
                "index": 0, "finish_reason": "tool_calls",
                "message": {"tool_calls": [llamada("uno", "1"), llamada("dos", "2")]},
            }],
        }
        for incluir in (True, False):
            with self.subTest(include_usage=incluir):
                eventos = [evento async for evento in chat._eventos_sinteticos(datos, incluir)]
                self.assertEqual(eventos[-1], b"data: [DONE]\n\n")
                chunks = [json.loads(evento[6:]) for evento in eventos[:-1]]
                self.assertEqual(
                    [item["index"] for item in chunks[0]["choices"][0]["delta"]["tool_calls"]],
                    [0, 1],
                )
                self.assertEqual(chunks[1]["choices"][0]["finish_reason"], "tool_calls")
                self.assertNotIn("usage", chunks[1])
                self.assertEqual(len(chunks), 3 if incluir else 2)
                if incluir:
                    self.assertEqual(chunks[2]["choices"], [])
                    self.assertEqual(chunks[2]["usage"], datos["usage"])

    async def test_llamadas_internas_no_se_filtran_en_respuestas_inconsistentes(self):
        interna = llamada("interna", "i")
        externa = llamada("externa", "e")
        eleccion = {
            "finish_reason": "stop",
            "message": {"role": "assistant", "tool_calls": [interna, externa]},
        }
        casos = (
            [eleccion],
            [{"finish_reason": "stop", "message": {"content": "listo"}}, eleccion],
        )
        for choices in casos:
            with self.subTest(choices=choices):
                motor = AsyncMock()
                respuesta = httpx.Response(200, json={"choices": choices})
                motor.enviar.return_value = respuesta
                ejecutar = AsyncMock()
                with patch("app.servicios.chat.motor", motor), patch(
                    "app.servicios.chat.servicio_skills.ejecutar", ejecutar,
                ):
                    with self.assertRaises(chat.ErrorChat) as fallo:
                        await chat._completar_con_herramientas(
                            None, {"messages": []}, {"interna"}, ["skill"], "agente", MetricasChat(), None,
                        )
                self.assertEqual(fallo.exception.estado, 502)
                ejecutar.assert_not_awaited()
                self.assertTrue(respuesta.is_closed)
