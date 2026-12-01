import asyncio
import json
import unittest
from unittest.mock import AsyncMock

from app.main import app
from app.nucleo.aplicacion import Aplicacion
from app.nucleo.enrutador import Enrutador
from app.nucleo.respuestas import RespuestaStreaming


class ContratoHTTPTests(unittest.IsolatedAsyncioTestCase):
    async def solicitud(self, router, camino, metodo, mensajes):
        enviados = []
        entrada = asyncio.Queue()
        for mensaje in mensajes:
            entrada.put_nowait(mensaje)

        async def send(mensaje):
            enviados.append(mensaje)

        aplicacion = Aplicacion(router, AsyncMock())
        await aplicacion.manejar_http({"path": camino, "method": metodo}, entrada.get, send)
        return enviados

    async def test_respuestas_json_y_errores_del_enrutador(self):
        router = Enrutador()

        @router.get("/prueba")
        async def prueba(solicitud):
            return 200, {"mensaje": "sí"}

        casos = [
            ("/prueba", "GET", 200, {"mensaje": "sí"}),
            ("/prueba", "POST", 405, {"error": {
                "message": "Método no permitido", "type": "invalid_request_error", "code": 405,
            }}),
            ("/ausente", "GET", 404, {"error": {
                "message": "Ruta no encontrada", "type": "not_found_error", "code": 404,
            }}),
        ]
        for camino, metodo, estado, cuerpo in casos:
            with self.subTest(camino=camino, metodo=metodo):
                enviados = await self.solicitud(router, camino, metodo, [])
                self.assertEqual(enviados[0]["status"], estado)
                self.assertEqual(json.loads(enviados[1]["body"]), cuerpo)
                if estado == 405:
                    self.assertIn((b"allow", b"GET"), enviados[0]["headers"])

    async def test_json_invalido_tiene_error_comun(self):
        router = Enrutador()

        @router.post("/prueba")
        async def prueba(solicitud):
            return 200, await solicitud.json()

        for cuerpo in (b"{", b"\xff"):
            with self.subTest(cuerpo=cuerpo):
                enviados = await self.solicitud(
                    router, "/prueba", "POST",
                    [{"type": "http.request", "body": cuerpo}],
                )
                self.assertEqual(enviados[0]["status"], 400)
                self.assertEqual(json.loads(enviados[1]["body"]), {"error": {
                    "message": "JSON inválido", "type": "invalid_request_error", "code": 400,
                }})

    async def test_stream_envia_fragmentos_sin_acumular(self):
        router = Enrutador()
        primer_fragmento_enviado = asyncio.Event()
        enviados = []

        async def eventos():
            yield b"data: primero\n\n"
            await primer_fragmento_enviado.wait()
            yield b"data: [DONE]\n\n"

        @router.post("/prueba")
        async def prueba(solicitud):
            return RespuestaStreaming(eventos())

        async def receive():
            await asyncio.Event().wait()

        async def send(mensaje):
            enviados.append(mensaje)
            if mensaje.get("body") == b"data: primero\n\n":
                primer_fragmento_enviado.set()

        aplicacion = Aplicacion(router, AsyncMock())
        await asyncio.wait_for(
            aplicacion.manejar_http({"path": "/prueba", "method": "POST"}, receive, send), 5,
        )
        self.assertEqual(enviados[0]["status"], 200)
        self.assertIn(
            (b"content-type", b"text/event-stream; charset=utf-8"),
            enviados[0]["headers"],
        )
        self.assertEqual([m["body"] for m in enviados[1:]], [
            b"data: primero\n\n", b"data: [DONE]\n\n", b"",
        ])
        self.assertEqual([m["more_body"] for m in enviados[1:]], [True, True, False])

    async def test_desconexion_cancela_y_cierra_el_generador(self):
        router = Enrutador()
        cerrado = asyncio.Event()
        esperando = asyncio.Event()
        entrada = asyncio.Queue()
        enviados = []

        async def eventos():
            try:
                yield b"data: primero\n\n"
                esperando.set()
                await asyncio.Event().wait()
            finally:
                cerrado.set()

        @router.post("/prueba")
        async def prueba(solicitud):
            return RespuestaStreaming(eventos())

        async def send(mensaje):
            enviados.append(mensaje)

        aplicacion = Aplicacion(router, AsyncMock())
        tarea = asyncio.create_task(aplicacion.manejar_http(
            {"path": "/prueba", "method": "POST"}, entrada.get, send,
        ))
        await asyncio.wait_for(esperando.wait(), 5)
        entrada.put_nowait({"type": "http.disconnect"})
        await asyncio.wait_for(tarea, 5)

        self.assertTrue(cerrado.is_set())
        self.assertEqual([m.get("body") for m in enviados[1:]], [b"data: primero\n\n"])

    async def test_error_en_stream_no_envia_segunda_respuesta(self):
        router = Enrutador()
        enviados = []

        async def eventos():
            yield b"data: primero\n\n"
            raise RuntimeError("error del flujo")

        @router.post("/prueba")
        async def prueba(solicitud):
            return RespuestaStreaming(eventos())

        async def receive():
            await asyncio.Event().wait()

        async def send(mensaje):
            enviados.append(mensaje)

        aplicacion = Aplicacion(router, AsyncMock())
        with self.assertRaisesRegex(RuntimeError, "error del flujo"):
            await aplicacion.manejar_http({"path": "/prueba", "method": "POST"}, receive, send)
        self.assertEqual(sum(m["type"] == "http.response.start" for m in enviados), 1)

    async def test_lifespan_cierra_recursos_al_apagar(self):
        cerrar = AsyncMock()
        aplicacion = Aplicacion(Enrutador(), cerrar)
        entrada = asyncio.Queue()
        entrada.put_nowait({"type": "lifespan.startup"})
        entrada.put_nowait({"type": "lifespan.shutdown"})
        enviados = []

        async def send(mensaje):
            enviados.append(mensaje)

        await aplicacion({"type": "lifespan"}, entrada.get, send)
        self.assertEqual(enviados, [
            {"type": "lifespan.startup.complete"},
            {"type": "lifespan.shutdown.complete"},
        ])
        cerrar.assert_awaited_once()

    async def test_rutas_sin_servicio_estan_pendientes(self):
        rutas = (("POST", "/v1/embeddings"),)
        for metodo, ruta in rutas:
            with self.subTest(ruta=ruta):
                enviados = []

                async def send(mensaje):
                    enviados.append(mensaje)

                await app.manejar_http({"path": ruta, "method": metodo}, AsyncMock(), send)
                self.assertEqual(enviados[0]["status"], 501)
                error = json.loads(enviados[1]["body"])["error"]
                self.assertIn("pendiente", error["message"])
                self.assertEqual((error["type"], error["code"]), ("server_error", 501))
