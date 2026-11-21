import json
import unittest

import httpx

from app import main


def sse(datos):
    return b"data: " + json.dumps(datos).encode("utf-8") + b"\n\n"


class ContextoTests(unittest.IsolatedAsyncioTestCase):
    def test_log_indica_campos_no_disponibles(self):
        with self.assertLogs("uvicorn.error", level="INFO") as logs:
            main._registrar_consumo({}, None, None)
        self.assertIn("entrada=no disponible", logs.output[0])
        self.assertIn("ocupacion=no disponible", logs.output[0])
        self.assertIn("motivo=no disponible", logs.output[0])
        self.assertIn("prompt_tokens_s=no disponible generacion_tokens_s=no disponible", logs.output[0])
        self.assertIn("cache_tokens=no disponible prompt_nuevos=no disponible", logs.output[0])

    def test_tokens_de_cache_invalidos_no_se_registran(self):
        with self.assertLogs("uvicorn.error", level="INFO") as logs:
            main._registrar_consumo({"timings": {"cache_n": True, "prompt_n": -1}}, None, "stop")
        self.assertIn("cache_tokens=no disponible prompt_nuevos=no disponible", logs.output[0])

    def test_velocidades_invalidas_no_se_registran_como_numeros(self):
        for valor in (True, -1, float("nan"), float("inf"), "100"):
            with self.subTest(valor=valor), self.assertLogs("uvicorn.error", level="INFO") as logs:
                main._registrar_consumo({"timings": {
                    "prompt_per_second": valor, "predicted_per_second": valor,
                }}, None, "stop")
            self.assertIn("prompt_tokens_s=no disponible generacion_tokens_s=no disponible", logs.output[0])

    def test_umbrales_y_metricas(self):
        self.assertEqual(main._aviso_contexto(799, 1000), "")
        self.assertIn("cerca", main._aviso_contexto(800, 1000))
        self.assertNotIn("muy cerca", main._aviso_contexto(949, 1000))
        self.assertIn("muy cerca", main._aviso_contexto(950, 1000))
        self.assertEqual(main._aviso_contexto(1000, None), "")
        self.assertEqual(main._tokens_uso({"timings": {
            "cache_n": 400, "prompt_n": 390, "predicted_n": 10,
        }}), 800)
        self.assertIsNone(main._tokens_uso({"timings": {"prompt_n": 800}}))

    async def test_respuesta_no_stream(self):
        async def verificar(total, formato=None):
            def responder(_):
                return httpx.Response(200, json={
                    "choices": [{"finish_reason": "stop", "message": {"content": "Respuesta"}}],
                    "usage": {"total_tokens": total},
                })
            payload = {"messages": [], "response_format": formato}
            async with httpx.AsyncClient(transport=httpx.MockTransport(responder)) as cliente:
                resultado = await main._completar_sin_stream(cliente, payload, contexto=1000)
            return json.loads(resultado.body)["choices"][0]["message"]["content"]
        self.assertEqual(await verificar(799), "Respuesta")
        self.assertIn("80 %", await verificar(800))
        self.assertIn("muy cerca", await verificar(950))
        self.assertEqual(await verificar(999, {"type": "json_object"}), "Respuesta")

    async def test_stream_aviso_antes_de_finish(self):
        async def verificar(total, formato=None):
            datos = (
                sse({"id": "test", "object": "chat.completion.chunk", "choices": [
                    {"index": 0, "delta": {"content": "Respuesta"}, "finish_reason": None}]})
                + sse({"id": "test", "object": "chat.completion.chunk", "choices": [
                    {"index": 0, "delta": {}, "finish_reason": "stop"}],
                    "timings": {"cache_n": 200, "prompt_n": total - 210, "predicted_n": 10}})
                + b"data: [DONE]\n\n"
            )
            respuesta = httpx.Response(200, stream=httpx.ByteStream(datos))
            async with httpx.AsyncClient() as cliente:
                salida = b"".join([fragmento async for fragmento in main._completar_con_stream(
                    cliente, {"messages": [], "response_format": formato}, respuesta, contexto=1000
                )])
            return salida.decode("utf-8")
        self.assertNotIn("Contexto", await verificar(799))
        resultado = await verificar(950)
        self.assertIn("muy cerca", resultado)
        eventos = [json.loads(linea[6:]) for linea in resultado.splitlines() if linea.startswith("data: {")]
        self.assertIn("muy cerca", eventos[-2]["choices"][0]["delta"]["content"])
        self.assertEqual(eventos[-1]["choices"][0]["finish_reason"], "stop")
        self.assertEqual(resultado.count("data: [DONE]"), 1)
        self.assertNotIn("Contexto", await verificar(950, {"type": "json_object"}))

    async def test_stream_con_texto_en_ultimo_evento(self):
        datos = sse({"choices": [{"index": 0, "delta": {"content": "Ultimo texto"},
            "finish_reason": "stop"}], "timings": {
                "cache_n": 0, "prompt_n": 799, "predicted_n": 1,
            }}) + b"data: [DONE]\n\n"
        respuesta = httpx.Response(200, stream=httpx.ByteStream(datos))
        async with httpx.AsyncClient() as cliente:
            salida = b"".join([fragmento async for fragmento in main._completar_con_stream(
                cliente, {"messages": []}, respuesta, contexto=1000
            )])
        datos_evento = json.loads(salida.splitlines()[0][6:])
        contenido = datos_evento["choices"][0]["delta"]["content"]
        self.assertTrue(contenido.startswith("Ultimo texto"))
        self.assertIn("80 %", contenido)

    async def test_log_sin_stream_muestra_motivo_y_consumo(self):
        respuesta = {"choices": [{"finish_reason": "length",
            "message": {"content": "contenido privado"}}],
            "usage": {"prompt_tokens": 700, "completion_tokens": 100, "total_tokens": 800},
            "timings": {"cache_n": 0, "prompt_n": 700,
                        "prompt_per_second": 543.66, "predicted_per_second": 61.78}}
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(lambda _: httpx.Response(200, json=respuesta))
        ) as cliente:
            with self.assertLogs("uvicorn.error", level="INFO") as logs:
                await main._completar_sin_stream(cliente, {"messages": []}, contexto=1000)
        self.assertEqual(len(logs.output), 1)
        self.assertIn("entrada=700 salida=100 total=800", logs.output[0])
        self.assertIn("contexto_por_slot=1000 ocupacion=80.0% motivo=length", logs.output[0])
        self.assertIn("prompt_tokens_s=543.66 generacion_tokens_s=61.78", logs.output[0])
        self.assertIn("cache_tokens=0 prompt_nuevos=700", logs.output[0])
        self.assertNotIn("contenido privado", logs.output[0])

    async def test_log_stream_usa_cache_y_uso_posterior_al_finish(self):
        datos = (
            sse({"choices": [{"index": 0, "delta": {"content": "privado"}, "finish_reason": None}]})
            + sse({"choices": [{"index": 0, "delta": {}, "finish_reason": "length"}],
                   "timings": {"cache_n": 200, "prompt_n": 500, "predicted_n": 100,
                               "prompt_per_second": 123.456, "predicted_per_second": 62.3}})
            + sse({"choices": [], "usage": {"prompt_tokens": 700,
                   "completion_tokens": 100, "total_tokens": 800}})
            + b"data: [DONE]\n\n"
        )
        respuesta = httpx.Response(200, stream=httpx.ByteStream(datos))
        async with httpx.AsyncClient() as cliente:
            with self.assertLogs("uvicorn.error", level="INFO") as logs:
                salida = b"".join([fragmento async for fragmento in main._completar_con_stream(
                    cliente, {"messages": []}, respuesta, contexto=1000)])
        self.assertEqual(len(logs.output), 1)
        self.assertIn("entrada=700 salida=100 total=800", logs.output[0])
        self.assertIn("ocupacion=80.0% motivo=length", logs.output[0])
        self.assertIn("prompt_tokens_s=123.46 generacion_tokens_s=62.30", logs.output[0])
        self.assertIn("cache_tokens=200 prompt_nuevos=500", logs.output[0])
        self.assertNotIn("privado", logs.output[0])
        self.assertEqual(salida.count(b"data: [DONE]"), 1)

    async def test_stream_entrega_usage_del_motor_despues_del_finish(self):
        uso = {"prompt_tokens": 700, "completion_tokens": 100, "total_tokens": 800,
               "prompt_tokens_details": {"cached_tokens": 200}}
        datos = (
            sse({"id": "test", "object": "chat.completion.chunk", "choices": [
                {"index": 0, "delta": {"content": "Respuesta"}, "finish_reason": None}]})
            + sse({"id": "test", "object": "chat.completion.chunk", "choices": [
                {"index": 0, "delta": {}, "finish_reason": "stop"}]})
            + sse({"id": "test", "object": "chat.completion.chunk", "choices": [], "usage": uso})
            + b"data: [DONE]\n\n"
        )
        respuesta = httpx.Response(200, stream=httpx.ByteStream(datos))
        async with httpx.AsyncClient() as cliente:
            salida = b"".join([fragmento async for fragmento in main._completar_con_stream(
                cliente, {"messages": [], "stream_options": {"include_usage": True}}, respuesta
            )])
        lineas = [linea[6:] for linea in salida.splitlines() if linea.startswith(b"data: ")]
        eventos = [json.loads(linea) for linea in lineas[:-1]]
        self.assertEqual(lineas[-1], b"[DONE]")
        self.assertEqual(eventos[-2]["choices"][0]["finish_reason"], "stop")
        self.assertEqual(eventos[-1]["choices"], [])
        self.assertEqual(eventos[-1]["usage"], uso)

    async def test_stream_construye_usage_solo_si_se_solicita_y_hay_tiempos_validos(self):
        for incluir in (True, False, None):
            with self.subTest(incluir=incluir):
                datos = (
                    sse({"id": "test", "object": "chat.completion.chunk", "choices": [
                        {"index": 0, "delta": {"content": "Hola"}, "finish_reason": "stop"}],
                        "timings": {"cache_n": 200, "prompt_n": 500, "predicted_n": 100}})
                    + b"data: [DONE]\n\n"
                )
                payload = {"messages": []}
                if incluir is not None:
                    payload["stream_options"] = {"include_usage": incluir}
                respuesta = httpx.Response(200, stream=httpx.ByteStream(datos))
                async with httpx.AsyncClient() as cliente:
                    salida = b"".join([fragmento async for fragmento in main._completar_con_stream(
                        cliente, payload, respuesta
                    )])
                lineas = [linea[6:] for linea in salida.splitlines() if linea.startswith(b"data: ")]
                eventos = [json.loads(linea) for linea in lineas[:-1]]
                self.assertEqual(lineas[-1], b"[DONE]")
                if incluir:
                    self.assertEqual(eventos[-2]["choices"][0]["finish_reason"], "stop")
                    self.assertEqual(eventos[-1], {
                        "id": "test", "object": "chat.completion.chunk", "choices": [],
                        "usage": {"prompt_tokens": 700, "completion_tokens": 100, "total_tokens": 800},
                    })
                else:
                    self.assertFalse(any("usage" in evento for evento in eventos))

    async def test_multiples_elecciones_no_estiman_usage_desde_tiempos_por_eleccion(self):
        tiempos = {"cache_n": 1, "prompt_n": 10, "predicted_n": 2}
        elecciones = [
            {"index": indice, "delta": {}, "finish_reason": "stop"} for indice in (0, 1)
        ]
        datos_stream = sse({"choices": elecciones, "timings": tiempos}) + b"data: [DONE]\n\n"
        respuesta = httpx.Response(200, stream=httpx.ByteStream(datos_stream))
        async with httpx.AsyncClient() as cliente:
            with self.assertLogs("uvicorn.error", level="WARNING"):
                salida = b"".join([fragmento async for fragmento in main._completar_con_stream(
                    cliente, {"messages": [], "n": 2, "stream_options": {"include_usage": True}}, respuesta
                )])
        self.assertNotIn(b'"usage"', salida)

        datos = {"choices": [{"message": {"content": "Hola"}, "finish_reason": "stop"}],
                 "timings": tiempos}
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(lambda _: httpx.Response(200, json=datos))
        ) as cliente:
            resultado = await main._completar_sin_stream(cliente, {"messages": [], "n": 2})
        self.assertNotIn("usage", json.loads(resultado.body))

    async def test_stream_mueve_usage_incluido_en_finish_y_avisa_si_falta(self):
        uso = {"prompt_tokens": 5, "completion_tokens": 1, "total_tokens": 6}
        for metricas in ({"usage": uso}, {"timings": {"cache_n": True, "prompt_n": 5, "predicted_n": 1}}, {}):
            with self.subTest(metricas=metricas):
                datos = sse({"choices": [{"index": 0, "delta": {"content": "Hola"},
                                          "finish_reason": "stop"}], **metricas}) + b"data: [DONE]\n\n"
                respuesta = httpx.Response(200, stream=httpx.ByteStream(datos))
                async with httpx.AsyncClient() as cliente:
                    with self.assertLogs("uvicorn.error", level="INFO") as logs:
                        salida = b"".join([fragmento async for fragmento in main._completar_con_stream(
                            cliente, {"messages": [], "stream_options": {"include_usage": True}}, respuesta
                        )])
                eventos = [json.loads(linea[6:]) for linea in salida.splitlines()
                           if linea.startswith(b"data: {")]
                if "usage" in metricas:
                    self.assertTrue(all("usage" not in evento for evento in eventos[:-1]))
                    self.assertEqual(eventos[-2]["choices"][0]["finish_reason"], "stop")
                    self.assertEqual(eventos[-1]["usage"], uso)
                else:
                    self.assertFalse(any("usage" in evento for evento in eventos))
                    self.assertIn("no proporciono metricas suficientes", "\n".join(logs.output))

    async def test_sin_stream_preserva_usage_o_lo_obtiene_de_tiempos_validos(self):
        existente = {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5,
                     "prompt_tokens_details": {"cached_tokens": 1}}
        tiempos = {"cache_n": 200, "prompt_n": 500, "predicted_n": 100}
        for metricas, esperado in (
            ({"usage": existente, "timings": tiempos}, existente),
            ({"timings": tiempos}, {"prompt_tokens": 700, "completion_tokens": 100, "total_tokens": 800}),
            ({"timings": {"cache_n": -1, "prompt_n": 500, "predicted_n": 100}}, None),
        ):
            with self.subTest(metricas=metricas):
                datos = {"choices": [{"finish_reason": "stop", "message": {"content": "Hola"}}], **metricas}
                async with httpx.AsyncClient(
                    transport=httpx.MockTransport(lambda _: httpx.Response(200, json=datos))
                ) as cliente:
                    resultado = await main._completar_sin_stream(cliente, {"messages": []})
                self.assertEqual(json.loads(resultado.body).get("usage"), esperado)
