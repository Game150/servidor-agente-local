import asyncio
import json
import os
import socket
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx

from app.main import app
from app.nucleo import config
from app.servicios import chat as servicio_chat
from app.servicios.configuracion_chat import Agente, ConfiguracionChat, MotorConfig, cargar_configuracion
from app.servicios import memoria
from app.servicios.compactacion import ResultadoCompactacion
from app.servicios.metricas_chat import MetricasChat
from app.servicios.motor_chat import ErrorMotor, MotorChat


class ProcesoFalso:
    """Imita a asyncio.subprocess.Process sin lanzar nada."""

    returncode = None
    stdout = None
    pid = 4321

    def terminate(self):
        self.returncode = 0

    async def wait(self):
        return self.returncode


class ChatTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.agente = Agente("agente", Path("modelo.gguf"), {"temperature": 0.3})
        self.config = ConfiguracionChat(Path("llama-server.exe"), 8080, 5, (self.agente,))

    async def solicitud(self, cuerpo, respuesta):
        entrada = asyncio.Queue()
        entrada.put_nowait({"type": "http.request", "body": json.dumps(cuerpo).encode()})
        enviados = []
        motor = AsyncMock()
        motor.liberar = AsyncMock()
        motor.enviar.return_value = respuesta

        async def send(mensaje):
            enviados.append(mensaje)

        with patch("app.servicios.chat.motor", motor), patch(
            "app.servicios.agentes.cargar_configuracion", return_value=self.config,
        ):
            await app.manejar_http(
                {"path": "/v1/chat/completions", "method": "POST"}, entrada.get, send,
            )
        return enviados, motor

    async def test_stream_envia_historial_y_parametros_y_registra_uso(self):
        eventos = (
            b'data: {"choices":[{"delta":{"content":"hola"}}]}\n\n'
            b'data: {"usage":{"prompt_tokens":12,"completion_tokens":3,'
            b'"prompt_tokens_details":{"cached_tokens":7}}}\n\n'
            b'data: [DONE]\n\n'
        )
        respuesta = httpx.Response(
            200, headers={"content-type": "text/event-stream"}, content=eventos,
        )
        mensajes = [{"role": "user", "content": "hola"}]
        with self.assertLogs("servidor", level="INFO") as logs:
            enviados, motor = await self.solicitud(
                {"model": "agente", "messages": mensajes, "stream": True}, respuesta,
            )
        self.assertEqual(motor.enviar.await_args.args[1], {
            "model": "local", "messages": mensajes, "stream": True,
            "stream_options": {"include_usage": True}, "temperature": 0.3,
        })
        self.assertEqual(b"".join(m.get("body", b"") for m in enviados), eventos)
        self.assertTrue(any("entrada=12 salida=3 cache=7" in linea for linea in logs.output))
        motor.liberar.assert_awaited_once()
        self.assertTrue(respuesta.is_closed)

    async def test_sin_stream_y_metricas_desde_timings(self):
        datos = {"choices": [], "timings": {"cache_n": 5, "prompt_n": 9, "predicted_n": 2}}
        respuesta = httpx.Response(200, json=datos)
        with self.assertLogs("servidor", level="INFO") as logs:
            enviados, motor = await self.solicitud(
                {"model": "agente", "messages": [{"role": "user", "content": "hola"}]}, respuesta,
            )
        self.assertEqual(enviados[0]["status"], 200)
        self.assertEqual(json.loads(enviados[1]["body"]), datos)
        self.assertTrue(any("entrada=14 salida=2 cache=5" in linea for linea in logs.output))
        self.assertNotIn("stream_options", motor.enviar.await_args.args[1])
        motor.liberar.assert_awaited_once()

    async def test_campos_no_admitidos_no_llegan_al_motor(self):
        respuesta = httpx.Response(200, json={})
        enviados, motor = await self.solicitud(
            {"model": "agente", "messages": [{}], "campo_privado": "secreto", "temperature": 0.5},
            respuesta,
        )
        self.assertEqual(enviados[0]["status"], 400)
        self.assertEqual(
            json.loads(enviados[1]["body"])["error"]["message"],
            "Campos no admitidos: campo_privado.",
        )
        motor.reservar.assert_not_awaited()

    async def test_chat_acepta_tres_skills_y_valida_modo(self):
        completar = AsyncMock(return_value=(200, {"ok": True}))
        cuerpo = {
            "model": "agente", "messages": [{"role": "user", "content": "hola"}],
            "skills": ["archivos", "web", "memoria"], "modo": "planificacion",
        }
        with patch("app.rutas.chat.chat.completar_chat", completar):
            enviados, _ = await self.solicitud(cuerpo, httpx.Response(200))
            self.assertEqual(enviados[0]["status"], 200)
            solicitud = completar.await_args.args[0]
            self.assertEqual(solicitud.skills_solicitadas, cuerpo["skills"])
            self.assertEqual(solicitud.modo, "planificacion")
            completar.reset_mock()
            enviados, _ = await self.solicitud({**cuerpo, "modo": "otro"}, httpx.Response(200))
            self.assertEqual(enviados[0]["status"], 400)
            completar.assert_not_awaited()

    async def test_skill_archivos_glob_exige_workspace_antes_de_reservar_motor(self):
        herramienta = {
            "type": "function",
            "function": {"name": "archivos_glob", "parameters": {"type": "object"}},
        }
        motor = AsyncMock()
        with patch("app.servicios.chat.motor", motor), patch(
            "app.servicios.chat.cargar_catalogo", return_value=object(),
        ), patch(
            "app.servicios.chat.buscar_agente", return_value=self.agente,
        ), patch(
            "app.servicios.chat.servicio_skills.preparar",
            return_value=("", [herramienta]),
        ), patch("app.servicios.chat.config_general.API_KEY", "clave"):
            with self.assertRaises(servicio_chat.ErrorChat) as fallo:
                await servicio_chat.completar_chat(
                    "agente", [{"role": "user", "content": "busca"}], False,
                    skills_solicitadas=["archivos"],
                )

        self.assertEqual(fallo.exception.estado, 400)
        self.assertIn("workspace_id", fallo.exception.datos["error"]["message"])
        motor.reservar.assert_not_awaited()

    async def test_limite_del_cliente_no_supera_el_del_agente(self):
        casos = ((128, 30, 30), (128, 300, 128), (None, 300, 300), (128, None, 128))
        for limite_agente, limite_cliente, esperado in casos:
            with self.subTest(agente=limite_agente, cliente=limite_cliente):
                parametros = {"temperature": 0.3}
                if limite_agente is not None:
                    parametros["max_tokens"] = limite_agente
                agente = Agente("agente", Path("modelo.gguf"), parametros)
                self.config = ConfiguracionChat(Path("llama-server.exe"), 8080, 5, (agente,))
                cuerpo = {"model": "agente", "messages": [{}]}
                if limite_cliente is not None:
                    cuerpo["max_completion_tokens"] = limite_cliente
                with self.assertLogs("servidor", level="INFO"):
                    enviados, motor = await self.solicitud(cuerpo, httpx.Response(200, json={}))
                self.assertEqual(enviados[0]["status"], 200)
                payload = motor.enviar.await_args.args[1]
                self.assertEqual(payload["max_tokens"], esperado)
                self.assertNotIn("max_completion_tokens", payload)
                self.assertEqual(payload["temperature"], 0.3)

    async def test_parametros_cliente_y_prompt_respetan_configuracion_forzada(self):
        mensajes = [{"role": "user", "content": "hola"}]
        agente = Agente(
            "agente", Path("modelo.gguf"), {"temperature": 0.3},
            perfil_prompt="desarrollo", system_prompt="Instrucción local.",
        )
        self.config = ConfiguracionChat(Path("llama-server.exe"), 8080, 5, (agente,))
        with self.assertLogs("servidor", level="INFO"):
            _, motor = await self.solicitud(
                {"model": "agente", "messages": mensajes, "temperature": 0.8},
                httpx.Response(200, json={}),
            )
        payload = motor.enviar.await_args.args[1]
        self.assertEqual(payload["temperature"], 0.8)
        self.assertEqual(payload["messages"][0]["role"], "system")
        self.assertIn("Eres agente de desarrollo", payload["messages"][0]["content"])
        self.assertIn("Instrucción local.", payload["messages"][0]["content"])
        self.assertIn("no hay herramientas disponibles", payload["messages"][0]["content"])
        for herramienta_inexistente in ("buscar_codigo", "buscar_texto", "cmdlets de PowerShell"):
            self.assertNotIn(herramienta_inexistente, payload["messages"][0]["content"])
        self.assertNotIn("tools", payload)
        self.assertEqual(mensajes, [{"role": "user", "content": "hola"}])

        agente_forzado = Agente(
            "agente", Path("modelo.gguf"), {"temperature": 0.3},
            forzar_parametros=True,
        )
        self.config = ConfiguracionChat(Path("llama-server.exe"), 8080, 5, (agente_forzado,))
        with self.assertLogs("servidor", level="INFO"):
            _, motor = await self.solicitud(
                {"model": "agente", "messages": mensajes, "temperature": 0.8},
                httpx.Response(200, json={}),
            )
        self.assertEqual(motor.enviar.await_args.args[1]["temperature"], 0.3)

    async def test_prompt_no_niega_herramientas_del_cliente(self):
        agente = Agente("agente", Path("modelo.gguf"), {}, perfil_prompt="desarrollo")
        self.config = ConfiguracionChat(Path("llama-server.exe"), 8080, 5, (agente,))
        herramienta = {"type": "function", "function": {"name": "buscar", "parameters": {}}}
        with self.assertLogs("servidor", level="INFO"):
            _, motor = await self.solicitud(
                {"model": "agente", "messages": [{"role": "user", "content": "hola"}],
                 "tools": [herramienta]},
                httpx.Response(200, json={}),
            )
        payload = motor.enviar.await_args.args[1]
        self.assertEqual(payload["tools"], [herramienta])
        self.assertNotIn("no hay herramientas disponibles", payload["messages"][0]["content"])

    async def test_skill_ejecuta_tool_local_y_reanuda_la_generacion(self):
        primero = httpx.Response(200, json={
            "id": "chatcmpl-1", "model": "local", "choices": [{
                "index": 0, "finish_reason": "tool_calls",
                "message": {
                    "role": "assistant", "content": None,
                    "tool_calls": [{
                        "id": "call-1", "type": "function",
                        "function": {"name": "memoria_buscar", "arguments": '{"consulta":"hola"}'},
                    }],
                },
            }],
        })
        segundo = httpx.Response(200, json={
            "id": "chatcmpl-2", "model": "local", "choices": [{
                "index": 0, "finish_reason": "stop",
                "message": {"role": "assistant", "content": "Lo recuerdo."},
            }],
        })
        entrada = asyncio.Queue()
        entrada.put_nowait({"type": "http.request", "body": json.dumps({
            "model": "agente", "messages": [{"role": "user", "content": "Hola"}],
            "skills": ["memoria"],
        }).encode()})
        enviados = []

        async def send(mensaje):
            enviados.append(mensaje)

        motor = AsyncMock()
        motor.liberar = AsyncMock()
        motor.enviar.side_effect = [primero, segundo]
        herramientas = [{
            "type": "function",
            "function": {"name": "memoria_buscar", "parameters": {"type": "object"}},
        }]
        with patch("app.servicios.chat.motor", motor), patch(
            "app.servicios.agentes.cargar_configuracion", return_value=self.config,
        ), patch(
            "app.servicios.chat.servicio_skills.preparar",
            return_value=("Instrucciones de memoria.", herramientas),
        ), patch(
            "app.servicios.chat.servicio_skills.obtener",
            return_value={"herramientas": ["memoria_buscar"]},
        ), patch(
            "app.servicios.chat.servicio_skills.ejecutar",
            new_callable=AsyncMock, return_value={"resultados": []},
        ) as ejecutar, self.assertLogs("servidor", level="INFO") as registros:
            await app.manejar_http(
                {"path": "/v1/chat/completions", "method": "POST"}, entrada.get, send,
            )
        self.assertEqual(enviados[0]["status"], 200)
        self.assertEqual(json.loads(enviados[1]["body"])["choices"][0]["message"]["content"], "Lo recuerdo.")
        self.assertEqual(motor.enviar.await_count, 2)
        segundo_payload = motor.enviar.await_args_list[1].args[1]
        self.assertEqual(segundo_payload["messages"][-1]["role"], "tool")
        self.assertEqual(json.loads(segundo_payload["messages"][-1]["content"]), {"resultados": []})
        ejecutar.assert_awaited_once()
        motor.liberar.assert_awaited_once()
        salida_log = "\n".join(registros.output)
        self.assertIn("agente=agente skill=memoria herramienta=memoria_buscar", salida_log)
        self.assertIn("Herramienta de skill ejecutada", salida_log)
        self.assertNotIn('"consulta":"hola"', salida_log)

    async def test_chat_skill_memoria_sqlite_real_reanuda_con_resultado(self):
        primero = httpx.Response(200, json={
            "id": "chatcmpl-1", "model": "local", "choices": [{
                "index": 0, "finish_reason": "tool_calls",
                "message": {
                    "role": "assistant", "content": None,
                    "tool_calls": [{
                        "id": "call-1", "type": "function",
                        "function": {
                            "name": "memoria_buscar",
                            "arguments": '{"consulta":"lenguaje preferido"}',
                        },
                    }],
                },
            }],
        })
        segundo = httpx.Response(200, json={
            "id": "chatcmpl-2", "model": "local",
            "usage": {"prompt_tokens": 10, "completion_tokens": 3},
            "choices": [{
                "index": 0, "finish_reason": "stop",
                "message": {"role": "assistant", "content": "Tu lenguaje preferido es Python."},
            }],
        })
        with tempfile.TemporaryDirectory() as directorio:
            raiz = Path(directorio)
            agentes_dir = raiz / "agentes"
            skills_dir = raiz / "skills"
            agentes_dir.mkdir()
            skills_dir.mkdir()
            (agentes_dir / "agente.yaml").write_text(
                "id: agente\nmodelo: modelo\nskills: [memoria]\n", encoding="utf-8",
            )
            (skills_dir / "memoria.yaml").write_text(
                "id: memoria\nnombre: Memoria\ndescripcion: Memoria local.\n"
                "instrucciones: Busca recuerdos relevantes.\n"
                "herramientas: [memoria_buscar]\nhabilitada: true\n",
                encoding="utf-8",
            )
            repo = memoria.RepositorioMemoria(raiz / "data" / "memoria.sqlite3")
            recuerdo = repo.guardar("agente", "Mi lenguaje preferido es Python.", "largo", {})
            repo.guardar("otro", "Mi lenguaje preferido es Rust.", "largo", {})

            entrada = asyncio.Queue()
            entrada.put_nowait({"type": "http.request", "body": json.dumps({
                "model": "agente",
                "messages": [{"role": "user", "content": "¿Cuál es mi lenguaje preferido?"}],
            }).encode()})
            enviados = []

            async def send(mensaje):
                enviados.append(mensaje)

            motor = AsyncMock()
            motor.enviar.side_effect = [primero, segundo]
            headers = []
            if app.clave_api:
                headers.append((b"authorization", f"Bearer {app.clave_api}".encode()))
            with patch.object(config, "AGENTES_DIR", agentes_dir), patch.object(
                config, "SKILLS_DIR", skills_dir,
            ), patch.object(config, "DATA_DIR", raiz / "data"), patch.object(
                config, "MODELOS_DIR", raiz,
            ), patch.object(config, "LLAMA_ROCM_RUNTIME_DIR", None), patch.object(
                memoria, "repositorio", repo,
            ), patch("app.servicios.chat.motor", motor):
                await app.manejar_http(
                    {"path": "/v1/chat/completions", "method": "POST", "headers": headers},
                    entrada.get, send,
                )

            self.assertEqual(enviados[0]["status"], 200)
            respuesta = json.loads(enviados[1]["body"])
            self.assertEqual(
                respuesta["choices"][0]["message"]["content"], "Tu lenguaje preferido es Python.",
            )
            self.assertEqual(motor.enviar.await_count, 2)
            payload = motor.enviar.await_args_list[1].args[1]
            self.assertEqual(payload["messages"][-2]["tool_calls"][0]["id"], "call-1")
            mensaje_tool = payload["messages"][-1]
            self.assertEqual(mensaje_tool["role"], "tool")
            self.assertEqual(mensaje_tool["tool_call_id"], "call-1")
            resultados = json.loads(mensaje_tool["content"])
            self.assertEqual([item["id"] for item in resultados], [recuerdo["id"]])
            self.assertEqual(resultados[0]["agente"], "agente")
            self.assertEqual(resultados[0]["contenido"], "Mi lenguaje preferido es Python.")
            motor.liberar.assert_awaited_once()

    async def test_chat_skill_archivos_usa_resultado_real_con_tool_call_simulada(self):
        primero = httpx.Response(200, json={
            "id": "chatcmpl-1", "model": "local", "choices": [{
                "index": 0, "finish_reason": "tool_calls",
                "message": {
                    "role": "assistant", "content": None,
                    "tool_calls": [{
                        "id": "call-archivos", "type": "function",
                        "function": {
                            "name": "archivos_leer",
                            "arguments": '{"ruta":"nota.txt"}',
                        },
                    }],
                },
            }],
        })
        segundo = httpx.Response(200, json={
            "id": "chatcmpl-2", "model": "local",
            "usage": {"prompt_tokens": 10, "completion_tokens": 3},
            "choices": [{
                "index": 0, "finish_reason": "stop",
                "message": {"role": "assistant", "content": "El archivo dice: contenido temporal."},
            }],
        })
        with tempfile.TemporaryDirectory() as directorio:
            raiz = Path(directorio)
            agentes_dir = raiz / "agentes"
            skills_dir = raiz / "skills"
            workspace = raiz / "workspace"
            agentes_dir.mkdir()
            skills_dir.mkdir()
            workspace.mkdir()
            workspaces_config = raiz / "workspaces.yaml"
            workspaces_config.write_text(
                f"workspaces:\n  - id: repo\n    nombre: Repo temporal\n    ruta: '{workspace}'\n",
                encoding="utf-8",
            )
            (workspace / "nota.txt").write_text("contenido temporal.", encoding="utf-8")
            (agentes_dir / "agente.yaml").write_text(
                "id: agente\nmodelo: modelo\n", encoding="utf-8",
            )
            (skills_dir / "archivos.yaml").write_text(
                "id: archivos\nnombre: Archivos\ndescripcion: Archivos temporales.\n"
                "instrucciones: Lee archivos de texto solicitados.\n"
                "herramientas: [archivos_leer]\nhabilitada: true\n",
                encoding="utf-8",
            )

            entrada = asyncio.Queue()
            entrada.put_nowait({"type": "http.request", "body": json.dumps({
                "model": "agente",
                "messages": [{"role": "user", "content": "Lee nota.txt"}],
                "skills": ["archivos"],
                "workspace_id": "repo",
            }).encode()})
            enviados = []

            async def send(mensaje):
                enviados.append(mensaje)

            motor = AsyncMock()
            motor.enviar.side_effect = [primero, segundo]
            with patch.object(config, "AGENTES_DIR", agentes_dir), patch.object(
                config, "SKILLS_DIR", skills_dir,
            ), patch.object(config, "DATA_DIR", raiz / "data"), patch.object(
                config, "WORKSPACES_CONFIG_PATH", workspaces_config,
            ), patch.object(config, "API_KEY", "clave-de-prueba"), patch(
                "app.servicios.chat.motor", motor,
            ):
                await app.manejar_http(
                    {"path": "/v1/chat/completions", "method": "POST"},
                    entrada.get, send,
                )

            self.assertEqual(enviados[0]["status"], 200)
            respuesta = json.loads(enviados[1]["body"])
            self.assertEqual(
                respuesta["choices"][0]["message"]["content"],
                "El archivo dice: contenido temporal.",
            )
            self.assertEqual(motor.enviar.await_count, 2)
            payload = motor.enviar.await_args_list[1].args[1]
            self.assertEqual(payload["messages"][-1]["role"], "tool")
            self.assertEqual(payload["messages"][-1]["tool_call_id"], "call-archivos")
            self.assertEqual(
                json.loads(payload["messages"][-1]["content"]),
                {
                    "ruta": "nota.txt", "linea_inicio": 1,
                    "linea_fin": 1, "contenido": "contenido temporal.",
                    "total_lineas": 1, "truncado": False,
                },
            )
            motor.liberar.assert_awaited_once()

    async def test_tools_y_stream_options_se_reenvian_sin_modificar_el_flujo(self):
        herramientas = [{
            "type": "function",
            "function": {"name": "leer", "parameters": {"type": "object", "properties": {}}},
        }]
        eventos = (
            b'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"id":"call_1",'
            b'"type":"function","function":{"name":"leer","arguments":"{}"}}]}}]}\n\n'
            b'data: [DONE]\n\n'
        )
        for incluir_uso in (True, False):
            with self.subTest(include_usage=incluir_uso):
                respuesta = httpx.Response(
                    200, headers={"content-type": "text/event-stream"}, content=eventos,
                )
                cuerpo = {
                    "model": "agente", "messages": [{"role": "user", "content": "hola"}],
                    "stream": True, "tools": herramientas,
                    "stream_options": {"include_usage": incluir_uso},
                }
                with self.assertLogs("servidor", level="INFO"):
                    enviados, motor = await self.solicitud(cuerpo, respuesta)
                payload = motor.enviar.await_args.args[1]
                self.assertEqual(payload["tools"], herramientas)
                self.assertEqual(payload["stream_options"], {"include_usage": incluir_uso})
                self.assertEqual(b"".join(m.get("body", b"") for m in enviados), eventos)

    async def test_opciones_incorrectas_se_rechazan_antes_de_iniciar_el_motor(self):
        casos = (
            {"max_completion_tokens": 0},
            {"max_completion_tokens": True},
            {"tools": {"type": "function"}},
            {"tools": ["inválida"]},
            {"tools": [{"type": "function", "function": {"name": []}}]},
            {"tools": [{"type": "function", "function": {"name": "leer", "parameters": []}}]},
            {"tools": [{"type": "function", "function": {}}]},
            {"stream_options": {"include_usage": True}},
            {"stream": True, "stream_options": {"include_usage": "sí"}},
            {"stream": True, "stream_options": {"desconocido": True}},
        )
        for opciones in casos:
            with self.subTest(opciones=opciones):
                cuerpo = {"model": "agente", "messages": [{}], **opciones}
                enviados, motor = await self.solicitud(cuerpo, httpx.Response(200, json={}))
                self.assertEqual(enviados[0]["status"], 400)
                motor.reservar.assert_not_awaited()

    async def test_agente_desconocido_devuelve_404_sin_reservar_motor(self):
        enviados, motor = await self.solicitud(
            {"model": "desconocido", "messages": [{}]}, httpx.Response(200, json={}),
        )
        self.assertEqual(enviados[0]["status"], 404)
        self.assertEqual(json.loads(enviados[1]["body"])["error"]["message"], "No existe el agente.")
        motor.reservar.assert_not_awaited()

    async def test_error_de_configuracion_se_expone_como_error_de_servicio(self):
        with patch("app.servicios.agentes.cargar_configuracion", side_effect=ValueError("inválida")):
            with self.assertLogs("servidor", level="ERROR"):
                with self.assertRaises(servicio_chat.ErrorChat) as fallo:
                    await servicio_chat.completar_chat("agente", [{}], False)
        self.assertEqual(fallo.exception.estado, 503)
        self.assertEqual(
            fallo.exception.datos["error"]["message"],
            "No se pudo cargar la configuración de chat.",
        )

    async def test_compactacion_devuelve_historial_sin_instrucciones_internas(self):
        casos = (
            ("Instrucción interna.", None),
            ("Instrucción interna.", {"role": "system", "content": "Regla del cliente."}),
            (None, None),
        )
        for instruccion, sistema in casos:
            agente = Agente("agente", Path("modelo.gguf"), {}, system_prompt=instruccion)
            self.config = ConfiguracionChat(Path("llama-server.exe"), 8080, 5, (agente,))
            for stream in (False, True):
                with self.subTest(instruccion=instruccion, sistema=sistema, stream=stream):
                    mensajes = ([sistema] if sistema else []) + [
                        {"role": "user", "content": "pregunta actual"},
                    ]
                    resumen = {"role": "user", "content": "resumen"}
                    motor = AsyncMock()
                    motor.enviar.return_value = httpx.Response(
                        200,
                        headers={"content-type": "text/event-stream"} if stream else {},
                        content=b"data: [DONE]\n\n" if stream else b'{"choices":[]}',
                    )

                    async def compactar_falso(configuracion, agente_actual, payload, umbral):
                        prefijo = payload["messages"][:1] if (
                            payload["messages"][0]["role"] == "system"
                        ) else []
                        return ResultadoCompactacion(
                            [*prefijo, resumen, payload["messages"][-1]],
                            100, 50, 200,
                        )

                    with patch("app.servicios.chat.motor", motor), patch(
                        "app.servicios.agentes.cargar_configuracion", return_value=self.config,
                    ), patch(
                        "app.servicios.chat.compactacion.compactar", side_effect=compactar_falso,
                    ):
                        resultado = await servicio_chat.completar_chat(
                            "agente", mensajes, stream, compactar_contexto=True,
                        )
                        if stream:
                            eventos = [evento async for evento in resultado.eventos]
                            await resultado.finalizar()
                            contexto = json.loads(eventos[0].decode().split("data: ", 1)[1])
                        else:
                            contexto = resultado[1]["contexto_compactado"]
                    esperado = ([sistema] if sistema else []) + [resumen, mensajes[-1]]
                    self.assertEqual(contexto["messages"], esperado)
                    if instruccion:
                        self.assertIn(
                            instruccion, motor.enviar.await_args.args[1]["messages"][0]["content"],
                        )
                    motor.liberar.assert_awaited_once()

    async def test_compactacion_con_skills_no_devuelve_instrucciones_internas(self):
        herramienta = {
            "type": "function",
            "function": {"name": "memoria_buscar", "parameters": {"type": "object"}},
        }
        mensajes = [{"role": "user", "content": "pregunta"}]
        resumen = {"role": "user", "content": "resumen"}
        motor = AsyncMock()
        motor.enviar.return_value = httpx.Response(200, json={
            "choices": [{"message": {"role": "assistant", "content": "respuesta"},
                         "finish_reason": "stop"}],
        })

        async def compactar_falso(configuracion, agente, payload, umbral):
            return ResultadoCompactacion(
                [payload["messages"][0], resumen, payload["messages"][-1]], 100, 50, 200,
            )

        with patch("app.servicios.chat.motor", motor), patch(
            "app.servicios.agentes.cargar_configuracion", return_value=self.config,
        ), patch(
            "app.servicios.chat.servicio_skills.preparar",
            return_value=("Instrucción de skill.", [herramienta]),
        ), patch("app.servicios.chat.compactacion.compactar", side_effect=compactar_falso):
            resultado = await servicio_chat.completar_chat(
                "agente", mensajes, True, skills_solicitadas=["memoria"],
                compactar_contexto=True,
            )
            eventos = [evento async for evento in resultado.eventos]
            await resultado.finalizar()
        contexto = json.loads(eventos[0].decode().split("data: ", 1)[1])
        self.assertEqual(contexto["messages"], [resumen, mensajes[0]])
        self.assertIn("Instrucción de skill.", motor.enviar.await_args.args[1]["messages"][0]["content"])
        motor.liberar.assert_awaited_once()

    async def test_error_del_motor_se_reenvia_y_libera_reserva(self):
        respuesta = httpx.Response(400, json={"error": {"message": "error del modelo"}})
        enviados, motor = await self.solicitud(
            {"model": "agente", "messages": [{}], "stream": True}, respuesta,
        )
        self.assertEqual(enviados[0]["status"], 400)
        self.assertEqual(json.loads(enviados[1]["body"])["error"]["message"], "error del modelo")
        motor.liberar.assert_awaited_once()
        self.assertTrue(respuesta.is_closed)

    async def test_desconexion_cierra_http_y_libera_reserva(self):
        esperando = asyncio.Event()
        cerrado = asyncio.Event()

        class Flujo(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield b'data: {"choices":[]}\n\n'
                esperando.set()
                await asyncio.Event().wait()

            async def aclose(self):
                cerrado.set()

        respuesta = httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=Flujo())
        motor = AsyncMock()
        motor.liberar = AsyncMock()
        motor.enviar.return_value = respuesta
        entrada = asyncio.Queue()
        entrada.put_nowait({"type": "http.request", "body": json.dumps({
            "model": "agente", "messages": [{}], "stream": True,
        }).encode()})

        async def send(mensaje):
            pass

        with patch("app.servicios.chat.motor", motor), patch(
            "app.servicios.agentes.cargar_configuracion", return_value=self.config,
        ), self.assertLogs("servidor", level="INFO"):
            tarea = asyncio.create_task(app.manejar_http(
                {"path": "/v1/chat/completions", "method": "POST"}, entrada.get, send,
            ))
            await asyncio.wait_for(esperando.wait(), 5)
            entrada.put_nowait({"type": "http.disconnect"})
            await asyncio.wait_for(tarea, 5)
        self.assertTrue(cerrado.is_set())
        motor.liberar.assert_awaited_once()

    def test_metricas_fragmentadas_y_valores_ausentes(self):
        metricas = MetricasChat()
        for fragmento in (
            b'data: {"timings":{"cache_', b'n":4,"prompt_n":6,',
            b'"predicted_n":2}}\r\n\r\n', b'data: [DONE]\n\n',
        ):
            metricas.observar(fragmento)
        with self.assertLogs("servidor", level="INFO") as logs:
            metricas.registrar("agente")
        self.assertTrue(metricas.completada)
        self.assertTrue(any("entrada=10 salida=2 cache=4" in linea for linea in logs.output))
        with self.assertLogs("servidor", level="INFO") as logs:
            MetricasChat().registrar("agente")
        self.assertTrue(any("entrada=no disponible" in linea for linea in logs.output))


class MotorTests(unittest.IsolatedAsyncioTestCase):
    async def test_integracion_con_proceso_http_controlado(self):
        programa = """
import http.server, json, sys
class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
    def do_POST(self):
        cuerpo = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        assert cuerpo['messages'][0]['content'] == 'hola'
        datos = (b'data: {"usage":{"prompt_tokens":8,"completion_tokens":2,'
                 b'"prompt_tokens_details":{"cached_tokens":3}}}\\n\\n'
                 b'data: [DONE]\\n\\n')
        self.send_response(200)
        self.send_header('Content-Type', 'text/event-stream')
        self.send_header('Content-Length', str(len(datos)))
        self.end_headers()
        self.wfile.write(datos)
http.server.ThreadingHTTPServer(('127.0.0.1', int(sys.argv[1])), Handler).serve_forever()
"""
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            puerto = sock.getsockname()[1]
        with tempfile.TemporaryDirectory() as directorio:
            modelo = Path(directorio) / "modelo.gguf"
            modelo.touch()
            agente = Agente("agente", modelo, {})
            config = ConfiguracionChat(Path(sys.executable), puerto, 10, (agente,))
            motor = MotorChat()
            crear_proceso = asyncio.create_subprocess_exec

            async def iniciar_falso(*args, **kwargs):
                return await crear_proceso(
                    sys.executable, "-u", "-c", programa, str(puerto),
                    stdin=asyncio.subprocess.DEVNULL,
                )

            entrada = asyncio.Queue()
            entrada.put_nowait({
                "type": "http.request",
                "body": json.dumps({
                    "model": "agente", "messages": [{"role": "user", "content": "hola"}],
                    "stream": True,
                }).encode(),
            })
            enviados = []

            async def send(mensaje):
                enviados.append(mensaje)

            try:
                with patch("app.servicios.chat.motor", motor), patch(
                    "app.servicios.agentes.cargar_configuracion", return_value=config,
                ), patch(
                    "app.servicios.motor_chat.asyncio.create_subprocess_exec",
                    side_effect=iniciar_falso,
                ), self.assertLogs("servidor", level="INFO") as logs:
                    await asyncio.wait_for(app.manejar_http(
                        {"path": "/v1/chat/completions", "method": "POST"}, entrada.get, send,
                    ), 15)
                self.assertEqual(enviados[0]["status"], 200)
                self.assertIn(b"data: [DONE]", b"".join(m.get("body", b"") for m in enviados))
                self.assertTrue(any("entrada=8 salida=2 cache=3" in linea for linea in logs.output))
            finally:
                await motor.cerrar()

    async def test_cambio_modelo_solo_detiene_proceso_propio(self):
        motor = MotorChat()
        config = ConfiguracionChat(Path("servidor.exe"), 8080, 5, ())
        uno = Agente("uno", Path("uno.gguf"), {})
        dos = Agente("dos", Path("dos.gguf"), {})
        primero, segundo = ProcesoFalso(), ProcesoFalso()
        with patch.object(Path, "is_file", return_value=True), patch.object(
            motor, "_puerto_ocupado", return_value=False,
        ), patch.object(motor, "_esperar_listo", new_callable=AsyncMock), patch(
            "app.servicios.motor_chat.asyncio.create_subprocess_exec",
            new_callable=AsyncMock, side_effect=[primero, segundo],
        ) as lanzar:
            await motor.preparar(config, uno)
            await motor.preparar(config, uno)
            self.assertEqual(lanzar.await_count, 1)
            await motor.preparar(config, dos)
            self.assertEqual(primero.returncode, 0)
            self.assertIsNone(segundo.returncode)
            await motor.cerrar()
        self.assertEqual(segundo.returncode, 0)

    async def test_puerto_ocupado_no_lanza_proceso(self):
        motor = MotorChat()
        config = ConfiguracionChat(Path("servidor.exe"), 8080, 5, ())
        agente = Agente("uno", Path("uno.gguf"), {})
        with patch.object(Path, "is_file", return_value=True), patch.object(
            motor, "_puerto_ocupado", return_value=True,
        ), patch("app.servicios.motor_chat.asyncio.create_subprocess_exec", new_callable=AsyncMock) as lanzar:
            with self.assertRaisesRegex(ErrorMotor, "ocupado"):
                await motor.preparar(config, agente)
            lanzar.assert_not_awaited()

    async def test_coordinador_permite_concurrencia_y_espera_cambio_de_agente(self):
        primero = Agente("uno", Path("uno.gguf"), {})
        segundo = Agente("dos", Path("dos.gguf"), {})
        config = ConfiguracionChat(Path("servidor.exe"), 8080, 5, (primero, segundo))
        activo = {"agente": None}
        motor = AsyncMock()
        motor.es_compatible = lambda configuracion, agente: activo["agente"] == agente.id
        motor.estado.return_value = {"activo": True}

        async def preparar(configuracion, agente):
            activo["agente"] = agente.id

        motor.preparar.side_effect = preparar
        from app.servicios.coordinador import Coordinador
        coordinador = Coordinador(motor)

        await coordinador.reservar(config, primero)
        await coordinador.reservar(config, primero)
        self.assertEqual(motor.preparar.await_count, 1)

        cambio = asyncio.create_task(coordinador.reservar(config, segundo))
        await asyncio.sleep(0)
        self.assertFalse(cambio.done())
        await coordinador.liberar()
        await asyncio.sleep(0)
        self.assertFalse(cambio.done())
        await coordinador.liberar()
        await asyncio.wait_for(cambio, 5)
        self.assertEqual(motor.preparar.await_count, 2)
        await coordinador.liberar()

    async def test_runtime_rocm_solo_se_agrega_al_entorno_del_motor(self):
        motor = MotorChat()
        runtime = Path("runtime") / "bin"
        configuracion = ConfiguracionChat(Path("servidor.exe"), 8080, 5, (), runtime)
        agente = Agente("uno", Path("modelo.gguf"), {})
        with patch.dict(os.environ, {"PATH": "path-original"}), patch.object(
            Path, "is_file", return_value=True,
        ), patch.object(
            motor, "_puerto_ocupado", return_value=False,
        ), patch.object(motor, "_esperar_listo", new_callable=AsyncMock), patch(
            "app.servicios.motor_chat.asyncio.create_subprocess_exec",
            new_callable=AsyncMock, return_value=ProcesoFalso(),
        ) as lanzar:
            await motor.preparar(configuracion, agente)
            entorno = lanzar.await_args.kwargs["env"]
            self.assertEqual(entorno["PATH"], str(runtime) + os.pathsep + "path-original")
            self.assertEqual(os.environ["PATH"], "path-original")
            await motor.cerrar()

    async def test_cambio_de_opciones_del_mismo_modelo_reinicia_motor(self):
        motor = MotorChat()
        config = ConfiguracionChat(Path("servidor.exe"), 8080, 5, ())
        uno = Agente("uno", Path("modelo.gguf"), {}, MotorConfig(("--ctx-size", "2048")))
        dos = Agente("dos", Path("modelo.gguf"), {}, MotorConfig(("--ctx-size", "4096")))
        primero, segundo = ProcesoFalso(), ProcesoFalso()
        with patch.object(Path, "is_file", return_value=True), patch.object(
            motor, "_puerto_ocupado", return_value=False,
        ), patch.object(motor, "_esperar_listo", new_callable=AsyncMock), patch(
            "app.servicios.motor_chat.asyncio.create_subprocess_exec",
            new_callable=AsyncMock, side_effect=[primero, segundo],
        ) as lanzar:
            await motor.preparar(config, uno)
            self.assertIn("--ctx-size", lanzar.await_args.args)
            self.assertIn("2048", lanzar.await_args.args)
            await motor.preparar(config, dos)
            self.assertEqual(primero.returncode, 0)
            self.assertIn("4096", lanzar.await_args.args)
            await motor.cerrar()

    def test_busqueda_recursiva_detecta_modelos_ambiguos(self):
        with tempfile.TemporaryDirectory() as directorio:
            raiz = Path(directorio)
            (raiz / "uno").mkdir()
            modelo = raiz / "uno" / "modelo.gguf"
            modelo.touch()
            self.assertEqual(MotorChat._resolver_modelo(raiz / "modelo.gguf"), modelo)
            (raiz / "dos").mkdir()
            (raiz / "dos" / "modelo.gguf").touch()
            with self.assertRaisesRegex(ErrorMotor, "varios modelos"):
                MotorChat._resolver_modelo(raiz / "modelo.gguf")
            self.assertEqual(MotorChat._resolver_modelo(modelo), modelo)


class ConfiguracionTests(unittest.TestCase):
    def setUp(self):
        runtime = patch.object(config, "LLAMA_ROCM_RUNTIME_DIR", None)
        runtime.start()
        self.addCleanup(runtime.stop)

    def test_rechaza_parametros_que_reemplazarian_el_payload(self):
        with tempfile.TemporaryDirectory() as directorio:
            (Path(directorio) / "uno.yaml").write_text(
                "id: uno\nmodelo: uno.gguf\nparametros:\n  messages: []\n", encoding="utf-8",
            )
            with patch.object(config, "AGENTES_DIR", Path(directorio)):
                with self.assertRaisesRegex(ValueError, "reservados"):
                    cargar_configuracion()

    def test_resuelve_modelos_en_carpeta_externa_o_ruta_absoluta(self):
        with tempfile.TemporaryDirectory() as directorio:
            carpeta = Path(directorio) / "modelos"
            absoluto = Path(directorio) / "otro" / "dos.gguf"
            archivos = Path(directorio) / "agentes"
            archivos.mkdir()
            (archivos / "uno.yaml").write_text(
                "id: uno\nmodelo: uno\nparametros:\n  forzar: true\n  temperature: 0.6\n"
                "motor:\n  ctx_size: 4096\n  gpu_layers: 99\n  extra_args: [--jinja]\n",
                encoding="utf-8",
            )
            (archivos / "dos.yaml").write_text(
                f"id: dos\nmodelo: '{absoluto}'\n", encoding="utf-8",
            )
            (archivos / "tres.yaml").write_text(
                "id: tres\nmodelo: 'Qwen\\subcarpeta\\tres'\n", encoding="utf-8",
            )
            with patch.object(config, "MODELOS_DIR", carpeta), patch.object(config, "AGENTES_DIR", archivos):
                cargada = cargar_configuracion()
            agentes = {agente.id: agente for agente in cargada.agentes}
            self.assertEqual(agentes["uno"].modelo, carpeta / "uno.gguf")
            self.assertEqual(agentes["dos"].modelo, absoluto)
            self.assertEqual(
                agentes["tres"].modelo, carpeta / "Qwen" / "subcarpeta" / "tres.gguf",
            )
            self.assertEqual(agentes["uno"].parametros, {"temperature": 0.6})
            self.assertEqual(agentes["uno"].motor.argumentos, (
                "--ctx-size", "4096", "--n-gpu-layers", "99", "--jinja",
            ))

    def test_rechaza_yaml_invalido_ids_duplicados_y_prompts_no_soportados(self):
        with tempfile.TemporaryDirectory() as directorio:
            carpeta = Path(directorio)
            primero = carpeta / "uno.yaml"
            segundo = carpeta / "dos.yml"
            with patch.object(config, "AGENTES_DIR", carpeta):
                primero.write_text("id: [\n", encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "YAML inválido"):
                    cargar_configuracion()
                primero.write_text("id: uno\nmodelo: uno\n", encoding="utf-8")
                segundo.write_text("id: uno\nmodelo: dos\n", encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "repetido"):
                    cargar_configuracion()
                segundo.write_text("id: dos\nmodelo: dos\ncampo_extra: hola\n", encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "campos no soportados"):
                    cargar_configuracion()

    def test_rechaza_argumentos_que_reemplazan_modelo_o_puerto(self):
        with tempfile.TemporaryDirectory() as directorio:
            archivo = Path(directorio) / "uno.yaml"
            with patch.object(config, "AGENTES_DIR", Path(directorio)):
                for argumento in ("--model=otro.gguf", "--port", "-motro.gguf"):
                    with self.subTest(argumento=argumento):
                        archivo.write_text(
                            f"id: uno\nmodelo: uno\nmotor:\n  extra_args: ['{argumento}']\n",
                            encoding="utf-8",
                        )
                        with self.assertRaisesRegex(ValueError, "modelo, host ni puerto"):
                            cargar_configuracion()

    def test_rechaza_opciones_motor_duplicadas_y_permite_min_p(self):
        with tempfile.TemporaryDirectory() as directorio:
            archivo = Path(directorio) / "uno.yaml"
            with patch.object(config, "AGENTES_DIR", Path(directorio)):
                for argumentos in (
                    "['--ctx-size', '4096']",
                    "['--ctx-size=4096']",
                    "['-c4096']",
                    "['--parallel', '2']",
                    "['--threads-batch', '8']",
                    "['--n-gpu-layers=99']",
                    "['--flash-attn', 'on']",
                    "['--cache-type-k', 'q8_0']",
                ):
                    with self.subTest(argumentos=argumentos):
                        archivo.write_text(
                            "id: uno\nmodelo: uno\nmotor:\n  ctx_size: 4096\n"
                            f"  extra_args: {argumentos}\n",
                            encoding="utf-8",
                        )
                        with self.assertRaisesRegex(ValueError, "duplicar opciones"):
                            cargar_configuracion()

                archivo.write_text(
                    "id: uno\nmodelo: uno\nmotor:\n  extra_args: ['--min-p', '0.05']\n",
                    encoding="utf-8",
                )
                cargada = cargar_configuracion()
                self.assertEqual(cargada.agentes[0].motor.argumentos, ("--min-p", "0.05"))

    def test_rechaza_parametros_yaml_que_no_son_json(self):
        with tempfile.TemporaryDirectory() as directorio:
            archivo = Path(directorio) / "uno.yaml"
            with patch.object(config, "AGENTES_DIR", Path(directorio)):
                for valor in ("2024-01-01", ".nan"):
                    with self.subTest(valor=valor):
                        archivo.write_text(
                            f"id: uno\nmodelo: uno\nparametros:\n  valor: {valor}\n",
                            encoding="utf-8",
                        )
                        with self.assertRaisesRegex(ValueError, "JSON válidos"):
                            cargar_configuracion()

    def test_rechaza_limite_invalido_del_agente(self):
        with tempfile.TemporaryDirectory() as directorio:
            archivo = Path(directorio) / "uno.yaml"
            with patch.object(config, "AGENTES_DIR", Path(directorio)):
                for valor in ("0", "true", "'100'"):
                    with self.subTest(valor=valor):
                        archivo.write_text(
                            f"id: uno\nmodelo: uno\nparametros:\n  max_tokens: {valor}\n",
                            encoding="utf-8",
                        )
                        with self.assertRaisesRegex(ValueError, "max_tokens debe ser un entero positivo"):
                            cargar_configuracion()

    def test_rechaza_runtime_rocm_inexistente(self):
        with tempfile.TemporaryDirectory() as directorio:
            carpeta = Path(directorio)
            (carpeta / "uno.yaml").write_text("id: uno\nmodelo: uno\n", encoding="utf-8")
            with patch.object(config, "AGENTES_DIR", carpeta), patch.object(
                config, "LLAMA_ROCM_RUNTIME_DIR", carpeta / "no-existe",
            ):
                with self.assertRaisesRegex(ValueError, "LLAMA_ROCM_RUNTIME_DIR"):
                    cargar_configuracion()
