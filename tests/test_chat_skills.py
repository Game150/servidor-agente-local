import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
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
    async def test_argumentos_internos_invalidos_permiten_corregir_sin_ejecutar(self):
        for argumentos in ("{dato_privado", "[]", None):
            with self.subTest(argumentos=argumentos):
                llamada_invalida = llamada("interna", "i")
                llamada_invalida["function"]["arguments"] = argumentos
                motor = AsyncMock()
                motor.enviar.side_effect = [
                    respuesta_llamadas([llamada_invalida]),
                    respuesta_llamadas([llamada("interna", "j")]),
                    httpx.Response(200, json={"choices": [{
                        "finish_reason": "stop", "message": {"content": "listo"},
                    }]}),
                ]
                ejecutar = AsyncMock(return_value={"resultado": "ok"})
                registrar = AsyncMock()
                payload = {"messages": []}
                with patch("app.servicios.chat.motor", motor), patch(
                    "app.servicios.chat.servicio_skills.obtener",
                    return_value={"herramientas": ["interna"]},
                ), patch("app.servicios.chat.servicio_skills.ejecutar", ejecutar), self.assertLogs(
                    "servidor", level="WARNING",
                ) as registros:
                    _, datos = await chat._completar_con_herramientas(
                        None, payload, {"interna"}, ["skill"], "agente",
                        MetricasChat(), None, registrar_herramienta=registrar,
                    )
                self.assertEqual(datos["choices"][0]["message"]["content"], "listo")
                self.assertIn("error", json.loads(payload["messages"][1]["content"]))
                self.assertEqual(registrar.await_count, 4)
                ejecutar.assert_awaited_once()
                self.assertNotIn("dato_privado", " ".join(registros.output))

    async def test_argumentos_ausentes_de_skill_generan_error_de_herramienta(self):
        llamada_invalida = llamada("interna", "i")
        del llamada_invalida["function"]["arguments"]
        with patch("app.servicios.chat.servicio_skills.obtener", return_value={"herramientas": ["interna"]}), patch(
            "app.servicios.chat.servicio_skills.ejecutar", new_callable=AsyncMock,
        ) as ejecutar:
            resultado = await chat._ejecutar_llamada(llamada_invalida, ["skill"], "agente", None)
        self.assertIn("error", json.loads(resultado["content"]))
        ejecutar.assert_not_awaited()

    async def test_workspace_activo_indica_como_listar_raiz(self):
        agente = Agente("agente", Path("modelo.gguf"), {})
        herramienta = {"type": "function", "function": {"name": "archivos_listar"}}
        with patch("app.servicios.chat.servicio_skills.preparar", return_value=("", [herramienta])), patch(
            "app.servicios.chat.servicio_skills.resolver_workspace",
            return_value=SimpleNamespace(nombre="Proyecto Alfa", id="alfa"),
        ), patch("app.servicios.chat.config_general.API_KEY", "clave"):
            _, instrucciones, _ = chat._preparar_skills(chat.SolicitudChat(
                "agente", [{"role": "user", "content": "Lista el workspace"}], False,
                skills_solicitadas=["archivos"], workspace_id="alfa", modo="agente",
            ), agente)
        self.assertIn("workspace ya está seleccionado", instrucciones)
        self.assertIn("archivos_listar sin ruta o con ruta '.'", instrucciones)
        self.assertIn("no significa que el workspace seleccionado no exista", instrucciones)

    async def test_modo_sin_workspace_conserva_web_y_memoria_y_oculta_archivos(self):
        agente = Agente("agente", Path("modelo.gguf"), {})
        catalogo = ConfiguracionChat(Path("llama-server"), 8080, 5, (agente,))
        nombres = ["archivos_leer", "web_search", "memoria_guardar"]
        herramientas = [{"type": "function", "function": {"name": nombre}} for nombre in nombres]
        with patch("app.servicios.chat.cargar_catalogo", return_value=catalogo), patch(
            "app.servicios.chat.servicio_skills.preparar", return_value=("Instrucciones.", herramientas),
        ):
            preparado = chat._preparar(chat.SolicitudChat(
                "agente", [{"role": "user", "content": "Investiga"}], False,
                skills_solicitadas=["archivos", "web", "memoria"], modo="planificacion",
            ))
        self.assertEqual(preparado.nombres_skill, {"web_search", "memoria_guardar"})
        self.assertIn("pide al usuario que seleccione un workspace", preparado.historial[0]["content"])
        self.assertIn("solo si el usuario lo solicita", preparado.historial[0]["content"])

    async def test_planificacion_rechaza_herramientas_de_modificacion(self):
        agente = Agente("agente", Path("modelo.gguf"), {})
        catalogo = ConfiguracionChat(Path("llama-server"), 8080, 5, (agente,))
        herramienta = {"type": "function", "function": {
            "name": "archivos_editar", "parameters": {"type": "object"},
        }}
        with patch("app.servicios.chat.cargar_catalogo", return_value=catalogo), patch(
            "app.servicios.chat.servicio_skills.preparar", return_value=("", [herramienta]),
        ):
            with self.assertRaises(chat.ErrorChat) as fallo:
                chat._preparar(chat.SolicitudChat(
                    "agente", [{"role": "user", "content": "Planifica"}], False,
                    skills_solicitadas=["archivos"], modo="planificacion", workspace_id="proyecto",
                ))
        self.assertEqual(fallo.exception.estado, 403)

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
