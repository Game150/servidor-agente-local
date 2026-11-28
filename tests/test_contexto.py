import json
import unittest
from copy import deepcopy
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import HTTPException

from app import main
from app.servicios.compactacion import Compactacion, _contar, _corte_seguro


def sse(datos):
    return b"data: " + json.dumps(datos).encode("utf-8") + b"\n\n"


def historial_extenso():
    return [
        {"role": "system", "content": "Instrucciones del cliente"},
        {"role": "user", "content": "Objetivo antiguo"},
        {"role": "assistant", "content": "Decisión", "reasoning_content": "razonamiento privado"},
        {"role": "user", "content": "Turno reciente"},
        {"role": "assistant", "tool_calls": [{"id": "uno", "type": "function",
         "function": {"name": "leer", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "uno", "content": "Resultado"},
        {"role": "assistant", "content": "Leído"},
        {"role": "user", "content": [{"type": "text", "text": "Ahora"}, {
            "type": "image_url", "image_url": {"url": "data:image/png;base64,abc"}}]},
    ]


class CompactacionTests(unittest.IsolatedAsyncioTestCase):
    async def test_tokenizacion_no_envia_datos_de_adjuntos_y_valida_respuesta(self):
        enviados = []

        def motor(request):
            enviados.append(json.loads(request.content))
            return httpx.Response(200, json={"tokens": [1] * 100})

        async with httpx.AsyncClient(transport=httpx.MockTransport(motor)) as cliente:
            cantidad = await _contar(cliente, "http://motor", {"messages": [{
                "role": "user", "content": [{"type": "image_url",
                "image_url": {"url": "data:image/png;base64,PRIVADO"}}]}]})
        self.assertEqual(cantidad, 115 + 32 + 2048)
        self.assertNotIn("PRIVADO", json.dumps(enviados))
        async with httpx.AsyncClient(transport=httpx.MockTransport(
            lambda _: httpx.Response(200, json={"tokens": "inválido"})
        )) as cliente:
            with self.assertRaises(HTTPException):
                await _contar(cliente, "http://motor", {"messages": []})

    async def test_api_compacta_en_stream_y_no_stream_solo_si_se_solicita(self):
        agente = {"id": "demo", "modelo": "modelo", "system_prompt": "Regla del agente",
                  "parametros": {"max_tokens": 100}, "motor": {"ctx_size": 2000, "parallel": 2}}
        historial = historial_extenso()
        historial[-1] = {"role": "user", "content": "Último turno"}
        originales = deepcopy(historial)
        peticiones = []

        def motor(request):
            cuerpo = json.loads(request.content)
            peticiones.append(cuerpo)
            if cuerpo.get("response_format"):
                return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {
                    "content": '{"resumen":"Decisiones","completo":true}'}}]})
            if cuerpo.get("stream"):
                return httpx.Response(200, content=sse({"choices": [{"index": 0, "delta": {
                    "content": "Respuesta"}, "finish_reason": "stop"}]}) + b"data: [DONE]\n\n")
            return httpx.Response(200, json={"choices": [{"finish_reason": "stop",
                "message": {"role": "assistant", "content": "Respuesta"}}]})

        async with httpx.AsyncClient(transport=httpx.MockTransport(motor)) as motor_cliente:
            anterior = getattr(main.app.state, "http", None)
            main.app.state.http = motor_cliente
            try:
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=main.app), base_url="http://test"
                ) as cliente:
                    with patch("app.main._agente_o_error", return_value=agente), \
                         patch("app.main._preparar_skills", return_value={}), \
                         patch("app.main.WEB_SEARCH_ENABLED", False), \
                         patch("app.main.CODE_SEARCH_ENABLED", False), \
                         patch("app.main._preparar_motor", new=AsyncMock()), \
                         patch.object(main.coordinador, "liberar", new=AsyncMock()), \
                         patch("app.servicios.compactacion._contar", new=AsyncMock(
                             side_effect=[750, 500, 300, 750, 500, 300])):
                        normal = await cliente.post("/v1/chat/completions", json={
                            "model": "demo", "messages": historial, "compactar_contexto": True})
                        flujo = await cliente.post("/v1/chat/completions", json={
                            "model": "demo", "messages": historial, "stream": True,
                            "compactar_contexto": True})
                        compatible = await cliente.post("/v1/chat/completions", json={
                            "model": "demo", "messages": historial})
            finally:
                main.app.state.http = anterior
        self.assertEqual(normal.status_code, 200)
        self.assertEqual(flujo.status_code, 200)
        self.assertEqual(compatible.status_code, 200)
        nuevos = normal.json()["contexto_compactado"]["messages"]
        eventos = [json.loads(linea[6:]) for linea in flujo.text.splitlines() if linea.startswith("data: {")]
        self.assertEqual(eventos[0]["contexto_compactado"]["messages"], nuevos)
        self.assertEqual(nuevos[0], originales[0])
        self.assertEqual(nuevos[2:], originales[3:])
        self.assertIn("Respuesta", flujo.text)
        self.assertEqual(flujo.text.count("data: [DONE]"), 1)
        self.assertNotIn("contexto_compactado", compatible.json())
        inferencias = [p for p in peticiones if not p.get("response_format")]
        self.assertTrue(all("compactar_contexto" not in p for p in peticiones))
        self.assertIn("Regla del agente", inferencias[0]["messages"][0]["content"])
        self.assertIn("Instrucciones del cliente", inferencias[0]["messages"][0]["content"])
        self.assertEqual(inferencias[-1]["messages"][1:], originales[1:])
        self.assertEqual(historial, originales)

    async def test_umbral_y_conservacion(self):
        historial = historial_extenso()
        original = deepcopy(historial)
        payload = {"messages": [{"role": "system", "content": "Sistema y agente"}, *historial[1:]],
                   "max_tokens": 100}
        peticiones = []

        def motor(request):
            peticiones.append(json.loads(request.content))
            return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {
                "content": json.dumps({"resumen": "Objetivo y decisión", "completo": True})}}]})

        compactacion = Compactacion(historial, 1000, "http://motor")
        async with httpx.AsyncClient(transport=httpx.MockTransport(motor)) as cliente:
            with patch("app.servicios.compactacion._contar", new=AsyncMock(side_effect=[749, 750, 500, 300, 300])):
                self.assertFalse(await compactacion.comprobar(cliente, payload))
                self.assertEqual(payload["messages"][1:], original[1:])
                self.assertTrue(await compactacion.comprobar(cliente, payload))
                self.assertFalse(await compactacion.comprobar(cliente, payload))
        self.assertEqual(historial, original)
        self.assertEqual(payload["messages"][0]["content"], "Sistema y agente")
        self.assertEqual(compactacion.historial[0], original[0])
        self.assertEqual(compactacion.historial[2:], original[3:])
        self.assertEqual(payload["messages"][2:], original[3:])
        self.assertIn("Objetivo y decisión", compactacion.historial[1]["content"])
        self.assertNotIn("razonamiento privado", json.dumps(peticiones))
        self.assertNotIn("tools", peticiones[0])
        self.assertEqual(peticiones[0]["model"], "local")
        self.assertEqual(len(peticiones), 1)

    def test_no_se_separan_cadenas_pendientes_o_invalidas(self):
        mensajes = historial_extenso()[1:]
        self.assertEqual(_corte_seguro(mensajes), 2)
        self.assertEqual(_corte_seguro(mensajes[:-3]), 0)
        incompleto = deepcopy(mensajes)
        incompleto[4]["tool_call_id"] = "otro"
        self.assertEqual(_corte_seguro(incompleto), 0)
        antiguo_multimodal = deepcopy(mensajes)
        antiguo_multimodal[0]["content"] = [{"type": "image_url", "image_url": {"url": "x"}}]
        self.assertEqual(_corte_seguro(antiguo_multimodal), 0)

    async def test_fallos_del_resumen_no_mutan_el_historial(self):
        respuestas = [
            {"choices": [{"finish_reason": "length", "message": {"content": '{"resumen":"x","completo":true}'}}]},
            {"choices": [{"finish_reason": "stop", "message": {"content": ""}}]},
            {"choices": [{"finish_reason": "stop", "message": {"content": '{"resumen":"x","completo":false}'}}]},
            {"choices": []},
        ]
        for respuesta in respuestas:
            with self.subTest(respuesta=respuesta):
                historial = historial_extenso()
                original = deepcopy(historial)
                payload = {"messages": [{"role": "system", "content": "sistema"}, *historial[1:]],
                           "max_tokens": 100}
                antes = deepcopy(payload)
                compactacion = Compactacion(historial, 1000, "http://motor")
                async with httpx.AsyncClient(transport=httpx.MockTransport(
                    lambda _: httpx.Response(200, json=respuesta)
                )) as cliente:
                    with patch("app.servicios.compactacion._contar", new=AsyncMock(side_effect=[750, 500])):
                        with self.assertRaises(HTTPException):
                            await compactacion.comprobar(cliente, payload)
                self.assertEqual(payload, antes)
                self.assertEqual(compactacion.historial, original)

    async def test_rechaza_resumen_que_no_deja_margen(self):
        historial = historial_extenso()
        payload = {"messages": [{"role": "system", "content": "sistema"}, *historial[1:]],
                   "max_tokens": 300}
        antes = deepcopy(payload)
        compactacion = Compactacion(historial, 1000, "http://motor")
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(
            200, json={"choices": [{"finish_reason": "stop", "message": {
                "content": '{"resumen":"datos","completo":true}'}}]}
        ))) as cliente:
            with patch("app.servicios.compactacion._contar", new=AsyncMock(side_effect=[750, 500, 720])):
                with self.assertRaises(HTTPException):
                    await compactacion.comprobar(cliente, payload)
        self.assertEqual(payload, antes)

    async def test_timeout_del_resumen_conserva_el_historial(self):
        historial = historial_extenso()
        payload = {"messages": [{"role": "system", "content": "sistema"}, *historial[1:]],
                   "max_tokens": 100}
        antes = deepcopy(payload)
        compactacion = Compactacion(historial, 1000, "http://motor")

        def timeout(request):
            raise httpx.ReadTimeout("sin respuesta", request=request)

        async with httpx.AsyncClient(transport=httpx.MockTransport(timeout)) as cliente:
            with patch("app.servicios.compactacion._contar", new=AsyncMock(side_effect=[750, 500])):
                with self.assertRaises(HTTPException):
                    await compactacion.comprobar(cliente, payload)
        self.assertEqual(payload, antes)
        self.assertEqual(compactacion.historial, historial)

    async def test_modo_compactacion_no_ejecuta_texto_ni_razonamiento(self):
        texto = '<execute>buscar_codigo("archivo", 5);</execute>'
        control = unittest.mock.Mock()
        control.cortado = False
        control.externas_chat = frozenset()
        control.ejecutar = AsyncMock()
        compactacion = unittest.mock.Mock()
        compactacion.cambios = False
        compactacion.comprobar = AsyncMock(return_value=False)
        payload = {"messages": [{"role": "user", "content": "consulta"}],
                   "tools": [{"type": "function", "function": {"name": "buscar_codigo"}}]}
        respuesta = {"choices": [{"finish_reason": "stop", "message": {
            "role": "assistant", "content": texto, "reasoning_content": texto}}]}
        datos_stream = sse({"choices": [{"index": 0, "delta": {
            "content": texto, "reasoning_content": texto}, "finish_reason": "stop"}]})
        datos_stream += b"data: [DONE]\n\n"
        async with httpx.AsyncClient(transport=httpx.MockTransport(
            lambda _: httpx.Response(200, json=respuesta)
        )) as cliente:
            normal = await main._completar_sin_stream(
                cliente, deepcopy(payload), busqueda_codigo=True, control=control, compactacion=compactacion)
            flujo = b"".join([fragmento async for fragmento in main._completar_con_stream(
                cliente, deepcopy(payload), httpx.Response(200, content=datos_stream),
                busqueda_codigo=True, control=control, compactacion=compactacion)])
        self.assertEqual(json.loads(normal.body)["choices"][0]["message"]["content"], texto)
        self.assertIn(b"<execute>", flujo)
        control.ejecutar.assert_not_awaited()

    async def test_comprueba_crecimiento_por_herramienta_interna(self):
        historial = historial_extenso()
        historial[-1] = {"role": "user", "content": "Ahora"}
        payload = {"messages": [{"role": "system", "content": "sistema"}, *historial[1:]],
                   "max_tokens": 100}
        llamada = {"id": "nueva", "type": "function", "function": {"name": "buscar_en_web", "arguments": "{}"}}
        peticiones = []

        def motor(request):
            datos = json.loads(request.content)
            peticiones.append(datos)
            if datos.get("response_format"):
                return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {
                    "content": '{"resumen":"objetivo","completo":true}'}}]})
            if len([p for p in peticiones if not p.get("response_format")]) == 1:
                return httpx.Response(200, json={"choices": [{"finish_reason": "tool_calls",
                    "message": {"role": "assistant", "tool_calls": [llamada]}}]})
            return httpx.Response(200, json={"choices": [{"finish_reason": "stop",
                "message": {"role": "assistant", "content": "Listo"}}]})

        control = unittest.mock.Mock()
        control.cortado = False
        control.externas_chat = frozenset()
        control.ejecutar = AsyncMock(return_value=[{"role": "tool", "tool_call_id": "nueva", "content": "datos"}])
        compactacion = Compactacion(historial, 1000, "http://motor")
        async with httpx.AsyncClient(transport=httpx.MockTransport(motor)) as cliente:
            with patch("app.servicios.compactacion._contar", new=AsyncMock(side_effect=[600, 750, 500, 400])), \
                 patch("app.main._es_herramienta_interna", return_value=True):
                resultado = await main._completar_sin_stream(
                    cliente, payload, contexto=1000, control=control, compactacion=compactacion)
        self.assertEqual(json.loads(resultado.body)["choices"][0]["message"]["content"], "Listo")
        self.assertTrue(compactacion.cambios)
        self.assertEqual(payload["messages"][-2]["tool_calls"][0]["id"], "nueva")
        self.assertEqual(payload["messages"][-1]["tool_call_id"], "nueva")

    async def test_stream_compacta_entre_vueltas_de_herramientas(self):
        historial = historial_extenso()
        historial[-1] = {"role": "user", "content": "Ahora"}
        payload = {"messages": [{"role": "system", "content": "sistema"}, *historial[1:]],
                   "max_tokens": 100}
        llamada = {"index": 0, "id": "nueva", "type": "function",
                   "function": {"name": "buscar_en_web", "arguments": "{}"}}
        inicial = sse({"choices": [{"index": 0, "delta": {"tool_calls": [llamada]},
                                    "finish_reason": None}]})
        inicial += sse({"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]})
        inicial += b"data: [DONE]\n\n"

        def motor(request):
            datos = json.loads(request.content)
            if datos.get("response_format"):
                return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {
                    "content": '{"resumen":"objetivo","completo":true}'}}]})
            return httpx.Response(200, content=sse({"choices": [{"index": 0, "delta": {
                "content": "Listo"}, "finish_reason": "stop"}]}) + b"data: [DONE]\n\n")

        control = unittest.mock.Mock()
        control.cortado = False
        control.externas_chat = frozenset()
        control.interceptar_externas.return_value = False
        control.ejecutar = AsyncMock(return_value=[{"role": "tool", "tool_call_id": "nueva", "content": "datos"}])
        compactacion = Compactacion(historial, 1000, "http://motor")
        async with httpx.AsyncClient(transport=httpx.MockTransport(motor)) as cliente:
            with patch("app.servicios.compactacion._contar", new=AsyncMock(side_effect=[600, 750, 500, 400])), \
                 patch("app.main._es_herramienta_interna", return_value=True):
                self.assertFalse(await compactacion.comprobar(cliente, payload))
                salida = b"".join([fragmento async for fragmento in main._completar_con_stream(
                    cliente, payload, httpx.Response(200, content=inicial), contexto=1000,
                    control=control, compactacion=compactacion)])
        self.assertIn(b"contexto_compactado", salida)
        self.assertIn(b"Listo", salida)
        self.assertEqual(salida.count(b"data: [DONE]"), 1)
        self.assertEqual(payload["messages"][-2]["tool_calls"][0]["id"], "nueva")
        self.assertEqual(payload["messages"][-1]["tool_call_id"], "nueva")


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
