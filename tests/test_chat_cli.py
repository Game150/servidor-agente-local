import io
import json
import unittest
from unittest.mock import Mock, patch

import httpx
from rich.console import Console

from chat_cli import (
    ChatCLI, ClienteAPI, ErrorCLI, ResultadoFlujo, construir_solicitud,
    iterar_eventos_sse, main,
)


class ChatCliTests(unittest.TestCase):
    def test_revision_exige_confirmar_y_solo_envia_el_id_mostrado(self):
        api = Mock()
        chat = ChatCLI(api)
        chat.sesion_id = "abc"
        propuesta = {
            "estado": "aprobacion", "plan": [], "mensajes": [],
            "aprobacion": {"id": "p1", "ruta": "nota.txt", "operacion": "crear", "diff": "+hola\n"},
        }
        api.enviar_json.return_value = {"estado": "lista", "plan": [], "mensajes": []}
        salida = io.StringIO()
        with patch("chat_cli.console", Console(file=salida, force_terminal=False)):
            chat._mostrar_sesion(propuesta)
            chat._enviar_mensaje("sí")
            api.enviar_json.assert_not_called()
            with patch.object(chat, "_confirmar", side_effect=[False, True]):
                chat._comando("/aprobar")
                api.enviar_json.assert_not_called()
                chat._comando("/aprobar")
        api.enviar_json.assert_called_once_with(
            "/agent/sessions/abc/approval", {"id": "p1", "aprobada": True},
        )
        self.assertIn("+hola", salida.getvalue())

    def test_sesion_crear_preguntar_y_reabrir(self):
        api = Mock()
        base = {
            "id": "abc", "agente": "uno", "skills": [], "workspace_id": None,
            "mensajes": [], "plan": [], "pregunta": None, "estado": "lista",
        }
        pendiente = {
            **base, "estado": "esperando", "pregunta": {"id": "q", "texto": "¿Qué opción?"},
            "plan": [{"descripcion": "Continuar", "estado": "pendiente"}],
        }
        final = {
            **base, "mensajes": [{"role": "assistant", "content": "Terminé"}],
        }
        api.enviar_json.side_effect = [base, pendiente, final]
        api.obtener_json.side_effect = lambda ruta: {
            "/agent/sessions/abc": pendiente,
            "/agents/uno": {"id": "uno", "skills": []},
        }[ruta]
        cli = ChatCLI(api)
        cli.agente = "uno"
        cli.datos_agente = {"id": "uno", "skills": []}
        salida = io.StringIO()
        with patch("chat_cli.console", Console(file=salida, force_terminal=False)):
            cli._comando("/sesion crear")
            cli._enviar_mensaje("Hazlo")
            self.assertEqual(cli.estado_sesion, "esperando")
            with patch.object(cli, "_confirmar", return_value=True):
                cli._comando("/sesion abrir abc")
            cli._enviar_mensaje("La primera")
        self.assertIn("¿Qué opción?", salida.getvalue())
        self.assertIn("Continuar", salida.getvalue())
        self.assertIn("Terminé", salida.getvalue())
        self.assertEqual(api.enviar_json.call_args.args, (
            "/agent/sessions/abc/turn", {"mensaje": "La primera"},
        ))

    def test_arranque_interactivo_elige_servidor_y_agente_sin_iniciar_motor(self):
        solicitudes = []

        def responder(solicitud):
            solicitudes.append((solicitud.method, str(solicitud.url)))
            if solicitud.url.path == "/v1/models":
                return httpx.Response(200, json={"data": [{"id": "uno"}, {"id": "dos"}]})
            if solicitud.url.path == "/agents/dos":
                return httpx.Response(200, json={"id": "dos", "skills": []})
            if solicitud.url.path == "/agent/skills":
                return httpx.Response(200, json={"skills": []})
            raise AssertionError(f"Solicitud inesperada: {solicitud.method} {solicitud.url.path}")

        def crear_cliente(url, clave):
            return ClienteAPI(url, clave, transport=httpx.MockTransport(responder))

        with patch.dict("os.environ", {}, clear=True), patch(
            "chat_cli.ClienteAPI", side_effect=crear_cliente,
        ), patch("chat_cli.Prompt.ask", side_effect=["http://servidor:8000", "2", "/exit"]):
            self.assertEqual(main([]), 0)

        self.assertEqual(solicitudes, [
            ("GET", "http://servidor:8000/v1/models"),
            ("GET", "http://servidor:8000/agents/dos"),
            ("GET", "http://servidor:8000/agent/skills"),
        ])

    def test_servidor_diferente_pide_clave_sin_enviar_la_del_entorno(self):
        autorizaciones = []

        def responder(solicitud):
            autorizaciones.append(solicitud.headers.get("authorization"))
            if solicitud.headers.get("authorization") != "Bearer clave-elegida":
                return httpx.Response(401, json={"error": {"message": "No autorizado"}})
            if solicitud.url.path == "/v1/models":
                return httpx.Response(200, json={"data": [{"id": "uno"}]})
            if solicitud.url.path == "/agents/uno":
                return httpx.Response(200, json={"id": "uno", "skills": []})
            if solicitud.url.path == "/agent/skills":
                return httpx.Response(200, json={"skills": []})
            raise AssertionError(f"Solicitud inesperada: {solicitud.method} {solicitud.url.path}")

        def crear_cliente(url, clave):
            return ClienteAPI(url, clave, transport=httpx.MockTransport(responder))

        with patch.dict("os.environ", {"API_KEY": "clave-entorno"}, clear=True), patch(
            "chat_cli.ClienteAPI", side_effect=crear_cliente,
        ), patch(
            "chat_cli.Prompt.ask",
            side_effect=["http://otro-servidor:8000", "clave-elegida", "1", "/exit"],
        ) as preguntar:
            self.assertEqual(main([]), 0)

        self.assertIsNone(autorizaciones[0])
        self.assertTrue(all(valor == "Bearer clave-elegida" for valor in autorizaciones[1:]))
        self.assertTrue(preguntar.call_args_list[1].kwargs["password"])

    def test_clave_no_ascii_permite_reintentar_sin_enviarla_ni_exponerla(self):
        autorizaciones = []

        def responder(solicitud):
            autorizaciones.append(solicitud.headers.get("authorization"))
            if solicitud.headers.get("authorization") != "Bearer clave-correcta":
                return httpx.Response(401, json={"error": {"message": "No autorizado"}})
            if solicitud.url.path == "/v1/models":
                return httpx.Response(200, json={"data": [{"id": "uno"}]})
            if solicitud.url.path == "/agents/uno":
                return httpx.Response(200, json={"id": "uno", "skills": []})
            if solicitud.url.path == "/agent/skills":
                return httpx.Response(200, json={"skills": []})
            raise AssertionError(f"Solicitud inesperada: {solicitud.url.path}")

        def crear_cliente(url, clave):
            return ClienteAPI(url, clave, transport=httpx.MockTransport(responder))

        salida = io.StringIO()
        with patch.dict("os.environ", {}, clear=True), patch(
            "chat_cli.ClienteAPI", side_effect=crear_cliente,
        ), patch("chat_cli.console", Console(file=salida, force_terminal=False)), patch(
            "chat_cli.Prompt.ask",
            side_effect=["clave-incorrecta", "clave-inválida", "clave-correcta", "1", "/exit"],
        ):
            self.assertEqual(main(["--server", "http://localhost:8000"]), 0)

        self.assertIn("ASCII imprimibles", salida.getvalue())
        self.assertNotIn("clave-inválida", salida.getvalue())
        self.assertIsNone(autorizaciones[0])
        self.assertEqual(autorizaciones[1], "Bearer clave-incorrecta")
        self.assertTrue(all(valor == "Bearer clave-correcta" for valor in autorizaciones[2:]))

    def test_clave_con_caracteres_de_control_se_rechaza(self):
        for clave in ("clave\n", "clave\x7f"):
            with self.subTest(clave=repr(clave)):
                with self.assertRaisesRegex(ErrorCLI, "ASCII imprimibles"):
                    ClienteAPI("http://localhost:8000", clave)

    def test_error_al_cambiar_agente_conserva_sesion_actual(self):
        def responder(solicitud):
            if solicitud.url.path == "/v1/models":
                return httpx.Response(200, json={"data": [{"id": "uno"}, {"id": "dos"}]})
            return httpx.Response(503, json={"error": {"message": "No disponible"}})

        with ClienteAPI("http://localhost:8000", transport=httpx.MockTransport(responder)) as api:
            chat = ChatCLI(api)
            chat.agente = "uno"
            chat.datos_agente = {"id": "uno", "skills": []}
            chat.mensajes = [{"role": "assistant", "content": "respuesta"}]
            with patch.object(chat, "_confirmar", return_value=True):
                with self.assertRaises(ErrorCLI):
                    chat._cambiar_agente("dos")
            self.assertEqual(chat.agente, "uno")
            self.assertEqual(chat.datos_agente["id"], "uno")
            self.assertEqual(chat.mensajes, [{"role": "assistant", "content": "respuesta"}])

    def test_menu_agente_puede_cancelarse_sin_perder_historial(self):
        api = Mock()
        api.obtener_json.return_value = {"data": [{"id": "uno"}, {"id": "dos"}]}
        chat = ChatCLI(api)
        chat.agente = "uno"
        chat.mensajes = [{"role": "user", "content": "hola"}]
        with patch("chat_cli.Prompt.ask", side_effect=["inválido", "/cancel"]):
            self.assertTrue(chat._comando("/agente"))
        self.assertEqual(chat.agente, "uno")
        self.assertEqual(chat.mensajes, [{"role": "user", "content": "hola"}])
        api.obtener_json.assert_called_once_with("/v1/models")

    def test_cancelar_selector_al_arrancar_no_consulta_detalles(self):
        api = Mock()
        api.obtener_json.return_value = {"data": [{"id": "uno"}]}
        chat = ChatCLI(api)
        with patch("chat_cli.Prompt.ask", return_value=""):
            chat.ejecutar()
        api.obtener_json.assert_called_once_with("/v1/models")

    def test_menus_seleccionan_por_numero_y_permiten_cancelar(self):
        api = Mock()
        api.obtener_json.side_effect = lambda ruta: {
            "/agent/skills": {"skills": [
                {"id": "memoria", "nombre": "Memoria", "habilitada": True, "herramientas": []},
                {"id": "web", "nombre": "Web", "habilitada": True, "herramientas": ["web_fetch"]},
            ]},
            "/agent/workspaces": {"workspaces": [
                {"id": "uno", "nombre": "Uno"}, {"id": "dos", "nombre": "Dos"},
            ]},
        }[ruta]
        chat = ChatCLI(api)
        chat.agente = "agente"
        chat.datos_agente = {"skills": []}
        with patch("chat_cli.Prompt.ask", side_effect=["2", "2", "", "/cancelar"]):
            chat._comando("/habilidades")
            chat._comando("/espacio")
            chat._comando("/habilidades")
            chat._comando("/espacio")
        self.assertEqual(chat.skills_override, ["web"])
        self.assertEqual(chat.workspace_id, "dos")

    def test_workspace_avisa_si_no_esta_activa_la_skill_de_archivos(self):
        chat = ChatCLI(None)
        chat.agente = "agente"
        chat.workspace_id = "proyecto"
        chat.datos_agente = {"skills": []}
        chat.catalogo_skills = {
            "archivos": {"herramientas": ["archivos_listar"], "habilitada": True},
        }
        salida = io.StringIO()
        terminal = Console(file=salida, force_terminal=False)
        with patch("chat_cli.console", terminal):
            chat._mostrar_seleccion()
        self.assertIn("no da acceso a archivos", salida.getvalue())

        chat.skills_override = ["archivos"]
        salida = io.StringIO()
        with patch("chat_cli.console", Console(file=salida, force_terminal=False)):
            chat._mostrar_seleccion()
        self.assertNotIn("no da acceso a archivos", salida.getvalue())

    def test_menu_skills_respeta_estado_y_permite_tres_skills(self):
        api = Mock()
        api.obtener_json.return_value = {"skills": [
            {"id": "uno", "nombre": "Uno", "habilitada": True, "herramientas": []},
            {"id": "dos", "nombre": "Dos", "habilitada": True, "herramientas": []},
            {"id": "tres", "nombre": "Tres", "habilitada": True, "herramientas": []},
            {"id": "web", "nombre": "Web", "habilitada": False, "herramientas": ["web_fetch"]},
        ]}
        chat = ChatCLI(api)
        chat.agente = "agente"
        chat.datos_agente = {"skills": ["uno"]}
        terminal = Console(file=io.StringIO(), force_terminal=False)
        with patch("chat_cli.console", terminal), patch(
            "chat_cli.Prompt.ask", side_effect=["4", "3"],
        ):
            chat._comando("/habilidades")
            chat.datos_agente["skills"].append("dos")
            chat._comando("/habilidades")
        self.assertEqual(chat.skills_override, ["uno", "dos", "tres"])
        self.assertIn("deshabilitada", terminal.file.getvalue())

    def test_modo_persiste_en_sesion_y_no_cambia_dentro_de_ella(self):
        api = Mock()
        api.enviar_json.return_value = {
            "id": "abc", "agente": "uno", "skills": [], "workspace_id": None,
            "modo": "planificacion", "mensajes": [], "plan": [], "estado": "lista",
        }
        api.obtener_json.side_effect = lambda ruta: {
            "/agent/sessions/abc": api.enviar_json.return_value,
            "/agents/uno": {"id": "uno", "skills": []},
        }[ruta]
        cli = ChatCLI(api)
        cli.agente = "uno"
        cli.datos_agente = {"skills": []}
        with patch("chat_cli.console", Console(file=io.StringIO())), patch.object(cli, "_confirmar", return_value=True):
            cli._comando("/modo planificacion")
            cli._comando("/sesion crear")
            self.assertEqual(api.enviar_json.call_args.args[1]["modo"], "planificacion")
            cli._comando("/modo agente")
            self.assertEqual(cli.modo, "planificacion")
            cli._comando("/nuevo")
            cli._comando("/modo agente")
            cli._comando("/sesion abrir abc")
        self.assertEqual(cli.modo, "planificacion")

    def test_arranque_activa_skills_habilitadas_y_permite_chat_sin_workspace(self):
        api = Mock()
        api.base_url = "http://localhost"
        api.obtener_json.side_effect = lambda ruta: {
            "/v1/models": {"data": [{"id": "uno"}]},
            "/agents/uno": {"id": "uno", "skills": []},
            "/agent/skills": {"skills": [
                {"id": "archivos", "nombre": "Archivos", "habilitada": True, "herramientas": ["archivos_leer"]},
                {"id": "web", "nombre": "Web", "habilitada": True, "herramientas": ["web_search"]},
                {"id": "memoria", "nombre": "Memoria", "habilitada": True, "herramientas": ["memoria_buscar"]},
                {"id": "otra", "nombre": "Otra", "habilitada": False, "herramientas": []},
            ]},
        }[ruta]
        cli = ChatCLI(api, agente_solicitado="uno")
        with patch("chat_cli.console", Console(file=io.StringIO())), patch.object(
            cli, "_leer_entrada", return_value="/exit",
        ):
            cli.ejecutar()
        self.assertEqual(cli._skills_activas(), ["archivos", "web", "memoria"])
        self.assertEqual(cli.modo, "agente")
        with patch("chat_cli.console", Console(file=io.StringIO())), patch.object(cli, "_enviar_turno") as enviar:
            cli._enviar_mensaje("Hola")
        enviar.assert_called_once()

    def test_ajustes_pendientes_se_aplican_solo_al_reintentar_con_confirmacion(self):
        api = Mock()
        api.obtener_json.side_effect = lambda ruta: {
            "/agent/skills": {"skills": [
                {"id": "web", "nombre": "Web", "habilitada": True, "herramientas": ["web_fetch"]},
            ]},
            "/agent/workspaces": {"workspaces": [{"id": "proyecto", "nombre": "Proyecto"}]},
        }[ruta]
        api.completar_stream.return_value = ResultadoFlujo("respuesta", None, None, "stop")
        chat = ChatCLI(api)
        chat.agente = "agente"
        chat.datos_agente = {"skills": []}
        chat.mensajes = [{"role": "user", "content": "pendiente"}]
        chat.pendiente = True
        chat._comando("/habilidades web")
        chat._comando("/espacio proyecto")
        chat._comando("/compactar activar")
        api.completar_stream.assert_not_called()
        with patch.object(chat, "_confirmar", side_effect=[False, True]):
            chat._comando("/reintentar")
            api.completar_stream.assert_not_called()
            chat._comando("/reintentar")
        cuerpo = api.completar_stream.call_args.args[0]
        self.assertEqual(cuerpo["skills"], ["web"])
        self.assertEqual(cuerpo["workspace_id"], "proyecto")
        self.assertTrue(cuerpo["compactar_contexto"])
        self.assertEqual(cuerpo["messages"], [{"role": "user", "content": "pendiente"}])
        self.assertFalse(chat.pendiente)

    def test_salir_confirma_si_hay_historial_y_conserva_estado_al_cancelar(self):
        chat = ChatCLI(None)
        self.assertFalse(chat._comando("/salir"))
        chat.mensajes = [{"role": "user", "content": "hola"}]
        chat.pendiente = True
        with patch.object(chat, "_confirmar", side_effect=[False, True]):
            self.assertTrue(chat._comando("/salir"))
            self.assertEqual(chat.mensajes, [{"role": "user", "content": "hola"}])
            self.assertTrue(chat.pendiente)
            self.assertFalse(chat._comando("/exit"))

    def test_parser_sse_agrupa_evento_y_varias_lineas_data(self):
        lineas = [
            "event: contexto_compactado",
            'data: {"messages":[',
            'data: {"role":"user","content":"hola"}]}',
            "",
            'data: {"choices":[{"delta":{"content":"ok"}}]}',
            "",
            "data: [DONE]",
            "",
        ]

        eventos = list(iterar_eventos_sse(lineas))

        self.assertEqual([evento.nombre for evento in eventos], [
            "contexto_compactado", "message", "message",
        ])
        self.assertEqual(json.loads(eventos[0].datos), {
            "messages": [{"role": "user", "content": "hola"}],
        })
        self.assertEqual(eventos[-1].datos, "[DONE]")

    def test_construir_solicitud_no_muta_historial_y_omite_opciones_no_solicitadas(self):
        mensajes = [{"role": "user", "content": "hola"}]

        cuerpo = construir_solicitud("agente", mensajes)

        self.assertEqual(cuerpo, {
            "model": "agente",
            "messages": mensajes,
            "stream": True,
            "stream_options": {"include_usage": True},
        })
        self.assertIsNot(cuerpo["messages"], mensajes)
        self.assertEqual(mensajes, [{"role": "user", "content": "hola"}])

    def test_stream_chat_lee_compactacion_contenido_y_metricas(self):
        eventos = (
            b"event: contexto_compactado\n"
            b'data: {"messages":[{"role":"user","content":"hola"}]}\n\n'
            b'data: {"choices":[{"delta":{"content":"respuesta"}}]}\n\n'
            b'data: {"choices":[{"delta":{},"finish_reason":"stop"}],'
            b'"usage":{"total_tokens":8}}\n\n'
            b"data: [DONE]\n\n"
        )

        def responder(solicitud):
            self.assertEqual(solicitud.url.path, "/v1/chat/completions")
            self.assertEqual(json.loads(solicitud.content)["model"], "agente")
            return httpx.Response(
                200, headers={"content-type": "text/event-stream"}, content=eventos,
            )

        fragmentos = []
        with ClienteAPI("http://localhost:8000", transport=httpx.MockTransport(responder)) as api:
            resultado = api.completar_stream(
                {"model": "agente", "messages": [], "stream": True}, fragmentos.append,
            )

        self.assertEqual(fragmentos, ["respuesta"])
        self.assertEqual(resultado.texto, "respuesta")
        self.assertEqual(resultado.mensajes_compactados, [
            {"role": "user", "content": "hola"},
        ])
        self.assertEqual(resultado.uso, {"total_tokens": 8})
        self.assertEqual(resultado.motivo_fin, "stop")

    def test_stream_chat_rechaza_llamadas_externas_y_no_las_ejecuta(self):
        eventos = (
            b'data: {"choices":[{"delta":{"tool_calls":[{"id":"call-1"}]}}]}\n\n'
            b"data: [DONE]\n\n"
        )

        def responder(_solicitud):
            return httpx.Response(
                200, headers={"content-type": "text/event-stream"}, content=eventos,
            )

        with ClienteAPI("http://localhost:8000", transport=httpx.MockTransport(responder)) as api:
            with self.assertRaisesRegex(ErrorCLI, "no las ejecuta"):
                api.completar_stream({"model": "agente"}, lambda _texto: None)

    def test_stream_acepta_evento_de_uso_sin_choices(self):
        eventos = (
            b'data: {"choices":[{"delta":{"content":"ok"},"finish_reason":"stop"}]}\n\n'
            b'data: {"usage":{"total_tokens":8}}\n\n'
            b"data: [DONE]\n\n"
        )
        transport = httpx.MockTransport(lambda solicitud: httpx.Response(
            200, headers={"content-type": "text/event-stream"}, content=eventos,
        ))
        with ClienteAPI("http://localhost:8000", transport=transport) as api:
            resultado = api.completar_stream({"model": "agente"}, lambda texto: None)
        self.assertEqual(resultado.texto, "ok")
        self.assertEqual(resultado.uso, {"total_tokens": 8})

    def test_descartar_pendiente_conserva_historial_y_respeta_cancelacion(self):
        chat = ChatCLI(None)
        historial = [
            {"role": "user", "content": "anterior"},
            {"role": "assistant", "content": "respuesta"},
            {"role": "user", "content": "fallido"},
        ]
        chat.mensajes = list(historial)
        chat.pendiente = True
        with patch.object(chat, "_confirmar", side_effect=[False, True]):
            chat._comando("/discard")
            self.assertEqual(chat.mensajes, historial)
            self.assertTrue(chat.pendiente)
            chat._comando("/discard")
        self.assertEqual(chat.mensajes, historial[:-1])
        self.assertFalse(chat.pendiente)

    def test_new_confirma_antes_de_borrar_historial(self):
        chat = ChatCLI(None)
        chat.mensajes = [{"role": "user", "content": "hola"}]
        with patch.object(chat, "_confirmar", side_effect=[False, True]):
            chat._comando("/new")
            self.assertEqual(len(chat.mensajes), 1)
            chat._comando("/new")
        self.assertEqual(chat.mensajes, [])

    def test_paste_envia_multilinea_y_permite_cancelar(self):
        chat = ChatCLI(None)
        chat.agente = "uno"
        terminal = Console(file=io.StringIO(), force_terminal=False)
        with patch("chat_cli.console", terminal), patch.object(
            terminal, "input", side_effect=["/ruta", "", "  texto", "/fin", "algo", "/cancelar"],
        ), patch.object(chat, "_enviar_turno") as enviar:
            chat._comando("/pegar")
            self.assertEqual(chat.mensajes, [{"role": "user", "content": "/ruta\n\n  texto"}])
            enviar.assert_called_once()
            chat.pendiente = False
            chat._comando("/paste")
            self.assertEqual(len(chat.mensajes), 1)
            enviar.assert_called_once()

    def test_sesion_con_fallo_descarta_solo_turno_y_envia_multilinea(self):
        enviados = []

        def responder(solicitud):
            if solicitud.url.path == "/v1/models":
                return httpx.Response(200, json={"data": [{"id": "uno"}]})
            if solicitud.url.path == "/agents/uno":
                return httpx.Response(200, json={"id": "uno", "skills": []})
            if solicitud.url.path == "/agent/skills":
                return httpx.Response(200, json={"skills": []})
            if solicitud.url.path == "/v1/chat/completions":
                enviados.append(json.loads(solicitud.content)["messages"])
                if len(enviados) == 2:
                    return httpx.Response(503, json={"error": {"message": "No disponible"}})
                return httpx.Response(
                    200, headers={"content-type": "text/event-stream"},
                    content=b'data: {"choices":[{"delta":{"content":"ok"}}]}\n\ndata: [DONE]\n\n',
                )
            raise AssertionError(f"Solicitud inesperada: {solicitud.url.path}")

        terminal = Console(file=io.StringIO(), force_terminal=False)
        with ClienteAPI("http://localhost:8000", transport=httpx.MockTransport(responder)) as api:
            chat = ChatCLI(api, agente_solicitado="uno")
            with patch("chat_cli.console", terminal), patch(
                "chat_cli.Prompt.ask",
                side_effect=["primero", "fallido", "/discard", "s", "/paste", "/exit", "s"],
            ), patch.object(terminal, "input", side_effect=["línea uno", "", "/ruta", "/end"]):
                chat.ejecutar()

        self.assertEqual(enviados[2], [
            {"role": "user", "content": "primero"},
            {"role": "assistant", "content": "ok"},
            {"role": "user", "content": "línea uno\n\n/ruta"},
        ])


if __name__ == "__main__":
    unittest.main()
