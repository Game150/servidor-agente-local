import json
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from app import main


class OpenAICompatibilityTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.overrides = main.app.dependency_overrides.copy()
        main.app.dependency_overrides[main.verificar_clave] = lambda: None

    async def asyncTearDown(self):
        main.app.dependency_overrides.clear()
        main.app.dependency_overrides.update(self.overrides)

    async def test_models_lists_configured_agent_ids(self):
        agentes = [
            {
                "id": nombre,
                "motor": {"ctx_size": 8192, "parallel": 2},
                "parametros": {"max_tokens": 256},
            }
            for nombre in ("desarrollador", "revisor")
        ]

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=main.app),
            base_url="http://testserver",
        ) as cliente:
            with (
                patch("app.main._agentes_o_error", return_value=agentes),
                patch("app.main.EMBEDDINGS_MODEL", ""),
            ):
                respuesta = await cliente.get("/v1/models")

        self.assertEqual(respuesta.status_code, 200)
        self.assertEqual(respuesta.json()["object"], "list")
        self.assertEqual(
            [modelo["id"] for modelo in respuesta.json()["data"]],
            ["desarrollador", "revisor"],
        )
        self.assertEqual(respuesta.json()["data"][0]["context_length"], 4096)
        self.assertEqual(respuesta.json()["data"][0]["max_tokens"], 256)

    async def test_models_publica_la_nueva_escala_de_desarrolladores(self):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=main.app), base_url="http://testserver",
        ) as cliente:
            with patch("app.main.EMBEDDINGS_MODEL", ""):
                respuesta = await cliente.get("/v1/models")
        self.assertEqual(respuesta.status_code, 200)
        modelos = {modelo["id"]: modelo for modelo in respuesta.json()["data"]}
        for identificador, contexto, salida in (
            ("desarrollador", 32768, 16384),
            ("desarrollador-pro", 32768, 8192),
            ("desarrollador-max", 24576, 8192),
            ("documentador-rapido", 32768, 4096),
        ):
            with self.subTest(agente=identificador):
                self.assertEqual(modelos[identificador]["context_length"], contexto)
                self.assertEqual(modelos[identificador]["max_tokens"], salida)
        self.assertNotIn("desarrollador-qwen3.5-9b", modelos)

    async def test_models_publica_el_perfil_phi(self):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=main.app), base_url="http://testserver",
        ) as cliente:
            with patch("app.main.EMBEDDINGS_MODEL", ""):
                respuesta = await cliente.get("/v1/models")

        self.assertEqual(respuesta.status_code, 200)
        modelos = {modelo["id"]: modelo for modelo in respuesta.json()["data"]}
        self.assertEqual(modelos["trabajo-phi-4-mini"]["context_length"], 32768)
        self.assertEqual(modelos["trabajo-phi-4-mini"]["max_tokens"], 8192)
        self.assertIn("trabajo-gemma-4-e4b", modelos)

    async def test_health_is_available_without_api_key(self):
        main.app.dependency_overrides.pop(main.verificar_clave, None)

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=main.app),
            base_url="http://testserver",
        ) as cliente:
            with patch("app.main.API_KEY", "local-test-key"):
                respuesta = await cliente.get("/health")

        self.assertEqual(respuesta.status_code, 200)
        self.assertEqual(respuesta.json(), {"status": "ok"})

    async def test_models_lists_embeddings_model_when_configured(self):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=main.app),
            base_url="http://testserver",
        ) as cliente:
            with (
                patch("app.main._agentes_o_error", return_value=[]),
                patch("app.main.EMBEDDINGS_MODEL", "nomic-embed-text"),
            ):
                respuesta = await cliente.get("/v1/models")

        self.assertEqual(respuesta.status_code, 200)
        self.assertEqual(
            [modelo["id"] for modelo in respuesta.json()["data"]],
            ["nomic-embed-text"],
        )

    async def test_chat_completion_routes_agent_and_preserves_openai_response(self):
        agente = {
            "id": "desarrollador",
            "system_prompt": "Responde de forma concisa.",
            "motor": {"ctx_size": 8192, "parallel": 1},
            "parametros": {
                "temperature": 0.3,
                "top_p": 0.9,
                "max_tokens": 256,
                "reasoning_budget_tokens": 1024,
                "forzar": False,
            },
        }
        peticiones_motor = []
        respuesta_modelo = {
            "id": "chatcmpl-test",
            "object": "chat.completion",
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": "Hola."},
                    "finish_reason": "stop",
                }
            ],
        }

        def responder_motor(peticion):
            peticiones_motor.append(json.loads(peticion.content))
            return httpx.Response(200, json=respuesta_modelo)

        cliente_anterior = getattr(main.app.state, "http", None)
        cliente_motor = httpx.AsyncClient(
            transport=httpx.MockTransport(responder_motor),
        )
        main.app.state.http = cliente_motor

        try:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=main.app),
                base_url="http://testserver",
            ) as cliente:
                with (
                    patch("app.main._agente_o_error", return_value=agente),
                    patch("app.main._preparar_motor", new=AsyncMock()),
                    patch.object(
                        main.coordinador,
                        "liberar",
                        new=AsyncMock(),
                    ),
                ):
                    respuesta = await cliente.post(
                        "/v1/chat/completions",
                        json={
                            "model": "desarrollador",
                            "messages": [{"role": "user", "content": "Hola"}],
                            "max_completion_tokens": 128,
                        },
                    )

            self.assertEqual(respuesta.status_code, 200)
            self.assertEqual(respuesta.json(), respuesta_modelo)
            payload_motor = peticiones_motor[0]
            self.assertEqual(payload_motor["model"], "local")
            self.assertEqual(payload_motor["max_tokens"], 128)
            self.assertEqual(payload_motor["reasoning_budget_tokens"], 1024)
            self.assertEqual(payload_motor["messages"][0]["role"], "system")
            self.assertIn("Responde de forma concisa.", payload_motor["messages"][0]["content"])
        finally:
            await cliente_motor.aclose()
            if cliente_anterior is None:
                del main.app.state.http
            else:
                main.app.state.http = cliente_anterior

    async def test_chat_completion_preserva_imagen_en_mensaje(self):
        agente = {
            "id": "vision",
            "system_prompt": "Describe la imagen.",
            "motor": {"ctx_size": 8192, "parallel": 1},
            "parametros": {"max_tokens": 64},
        }
        imagen = {"type": "image_url", "image_url": {"url": "data:image/png;base64,ZmFrZQ=="}}
        peticiones_motor = []

        def responder_motor(peticion):
            peticiones_motor.append(json.loads(peticion.content))
            return httpx.Response(200, json={
                "choices": [{"finish_reason": "stop", "message": {"content": "Respuesta"}}],
            })

        anterior = getattr(main.app.state, "http", None)
        main.app.state.http = httpx.AsyncClient(transport=httpx.MockTransport(responder_motor))
        try:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=main.app), base_url="http://testserver",
            ) as cliente:
                with (
                    patch("app.main._agente_o_error", return_value=agente),
                    patch("app.main._preparar_motor", new=AsyncMock()),
                    patch.object(main.coordinador, "liberar", new=AsyncMock()),
                ):
                    respuesta = await cliente.post("/v1/chat/completions", json={
                        "model": "vision",
                        "messages": [{"role": "user", "content": [
                            {"type": "text", "text": "¿Qué hay en la imagen?"}, imagen,
                        ]}],
                    })
            self.assertEqual(respuesta.status_code, 200)
            self.assertIn(imagen, peticiones_motor[0]["messages"][-1]["content"])
        finally:
            await main.app.state.http.aclose()
            if anterior is None:
                del main.app.state.http
            else:
                main.app.state.http = anterior

    async def test_api_key_uses_bearer_authentication(self):
        main.app.dependency_overrides.pop(main.verificar_clave, None)

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=main.app),
            base_url="http://testserver",
        ) as cliente:
            with (
                patch("app.main.API_KEY", "local-test-key"),
                patch("app.main._agentes_o_error", return_value=[]),
            ):
                sin_clave = await cliente.get("/v1/models")
                con_clave = await cliente.get(
                    "/v1/models",
                    headers={"Authorization": "Bearer local-test-key"},
                )

        self.assertEqual(sin_clave.status_code, 401)
        self.assertEqual(sin_clave.json()["error"]["type"], "authentication_error")
        self.assertEqual(con_clave.status_code, 200)

    async def test_unknown_agent_returns_openai_error_shape(self):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=main.app),
            base_url="http://testserver",
        ) as cliente:
            with patch("app.main.obtener_agente", return_value=None):
                respuesta = await cliente.post(
                    "/v1/chat/completions",
                    json={
                        "model": "inexistente",
                        "messages": [{"role": "user", "content": "Hola"}],
                    },
                )

        self.assertEqual(respuesta.status_code, 404)
        self.assertEqual(respuesta.json()["error"]["type"], "not_found_error")

    async def test_embeddings_uses_separate_model_and_preserves_response(self):
        respuesta_embeddings = {
            "object": "list",
            "data": [{"object": "embedding", "index": 0, "embedding": [0.1, 0.2]}],
            "model": "nomic-embed-text",
            "usage": {"prompt_tokens": 2, "total_tokens": 2},
        }
        peticiones_motor = []

        def responder_motor(peticion):
            peticiones_motor.append((str(peticion.url), json.loads(peticion.content)))
            return httpx.Response(200, json=respuesta_embeddings)

        cliente_anterior = getattr(main.app.state, "http", None)
        cliente_motor = httpx.AsyncClient(
            transport=httpx.MockTransport(responder_motor),
        )
        main.app.state.http = cliente_motor

        try:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=main.app),
                base_url="http://testserver",
            ) as cliente:
                with (
                    patch("app.main.EMBEDDINGS_MODEL", "nomic-embed-text"),
                    patch.object(main.motor_embeddings, "asegurar") as asegurar,
                    patch.object(
                        main.motor_embeddings,
                        "url",
                        "http://127.0.0.1:8081",
                    ),
                ):
                    respuesta = await cliente.post(
                        "/v1/embeddings",
                        json={
                            "model": "nomic-embed-text",
                            "input": ["hola"],
                            "encoding_format": "float",
                        },
                    )

            self.assertEqual(respuesta.status_code, 200)
            self.assertEqual(respuesta.json(), respuesta_embeddings)
            self.assertEqual(
                peticiones_motor,
                [(
                    "http://127.0.0.1:8081/v1/embeddings",
                    {
                        "model": "local",
                        "input": ["hola"],
                        "encoding_format": "float",
                    },
                )],
            )
            asegurar.assert_called_once()
        finally:
            await cliente_motor.aclose()
            if cliente_anterior is None:
                del main.app.state.http
            else:
                main.app.state.http = cliente_anterior

    async def test_embeddings_requires_configured_model(self):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=main.app),
            base_url="http://testserver",
        ) as cliente:
            with patch("app.main.EMBEDDINGS_MODEL", ""):
                respuesta = await cliente.post(
                    "/v1/embeddings",
                    json={"model": "local", "input": "hola"},
                )

        self.assertEqual(respuesta.status_code, 503)
        self.assertEqual(respuesta.json()["error"]["type"], "server_error")

    async def test_streaming_returns_server_sent_events(self):
        fragmento = b"data: [DONE]\n\n"

        def responder_motor(_):
            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                stream=httpx.ByteStream(fragmento),
            )

        cliente_anterior = getattr(main.app.state, "http", None)
        cliente_motor = httpx.AsyncClient(
            transport=httpx.MockTransport(responder_motor),
        )
        main.app.state.http = cliente_motor

        try:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=main.app),
                base_url="http://testserver",
            ) as cliente:
                with (
                    patch(
                        "app.main._agente_o_error",
                        return_value={
                            "system_prompt": "Sistema",
                            "parametros": {},
                            "motor": {"ctx_size": 8192, "parallel": 1},
                        },
                    ),
                    patch("app.main._preparar_motor", new=AsyncMock()),
                    patch.object(
                        main.coordinador,
                        "liberar",
                        new=AsyncMock(),
                    ) as liberar,
                ):
                    respuesta = await cliente.post(
                        "/v1/chat/completions",
                        json={
                            "model": "desarrollador",
                            "messages": [{"role": "user", "content": "Hola"}],
                            "stream": True,
                        },
                    )

            self.assertEqual(respuesta.status_code, 200)
            self.assertIn("text/event-stream", respuesta.headers["content-type"])
            self.assertEqual(respuesta.content, fragmento)
            liberar.assert_awaited_once()
        finally:
            await cliente_motor.aclose()
            if cliente_anterior is None:
                del main.app.state.http
            else:
                main.app.state.http = cliente_anterior

    async def test_streaming_reenvia_opcion_y_uso_al_cliente(self):
        peticiones = []
        uso = {"prompt_tokens": 12, "completion_tokens": 3, "total_tokens": 15}
        fragmentos = [
            {"id": "test", "object": "chat.completion.chunk", "choices": [{
                "index": 0, "delta": {"content": "Hola"}, "finish_reason": "stop",
            }]},
            {"id": "test", "object": "chat.completion.chunk", "choices": [], "usage": uso},
        ]
        stream = b"".join(
            b"data: " + json.dumps(evento).encode() + b"\n\n" for evento in fragmentos
        ) + b"data: [DONE]\n\n"

        def responder_motor(peticion):
            peticiones.append(json.loads(peticion.content))
            return httpx.Response(200, stream=httpx.ByteStream(stream))

        anterior = getattr(main.app.state, "http", None)
        main.app.state.http = httpx.AsyncClient(transport=httpx.MockTransport(responder_motor))
        try:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=main.app), base_url="http://testserver",
            ) as cliente:
                with (
                    patch("app.main._agente_o_error", return_value={
                        "system_prompt": "Sistema", "parametros": {},
                        "motor": {"ctx_size": 8192, "parallel": 1},
                    }),
                    patch("app.main._preparar_motor", new=AsyncMock()),
                    patch.object(main.coordinador, "liberar", new=AsyncMock()),
                ):
                    respuesta = await cliente.post("/v1/chat/completions", json={
                        "model": "desarrollador",
                        "messages": [{"role": "user", "content": "Hola"}],
                        "stream": True,
                        "stream_options": {"include_usage": True},
                    })
            self.assertEqual(respuesta.status_code, 200)
            self.assertEqual(peticiones[0]["stream_options"], {"include_usage": True})
            lineas = [linea[6:] for linea in respuesta.content.splitlines()
                      if linea.startswith(b"data: ")]
            self.assertEqual(json.loads(lineas[-3])["choices"][0]["finish_reason"], "stop")
            self.assertEqual(json.loads(lineas[-2])["usage"], uso)
            self.assertEqual(lineas[-1], b"[DONE]")
        finally:
            await main.app.state.http.aclose()
            if anterior is None:
                del main.app.state.http
            else:
                main.app.state.http = anterior


if __name__ == "__main__":
    unittest.main()
