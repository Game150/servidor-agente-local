import asyncio
import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import httpx

from app.main import app
from app.nucleo import config
from app.nucleo.aplicacion import Aplicacion
from app.nucleo.enrutador import Enrutador
from app.rutas import mcp as rutas_mcp
from app.servicios.configuracion_chat import Agente, ConfiguracionChat, cargar_configuracion
from app.servicios.chat import completar_chat
from app.servicios.logs_motor import resumir_linea, volcar_salida
from app.servicios.motor_chat import MotorChat


class ProcesoFalso:
    pid = 1234
    returncode = None

    def terminate(self):
        self.returncode = 0

    async def wait(self):
        return self.returncode


async def solicitud(aplicacion, metodo, ruta, cuerpo=None, headers=(), query=b""):
    entrada = asyncio.Queue()
    if cuerpo is not None:
        entrada.put_nowait({
            "type": "http.request",
            "body": json.dumps(cuerpo).encode(),
        })
    enviados = []

    async def send(mensaje):
        enviados.append(mensaje)

    await aplicacion.manejar_http(
        {"path": ruta, "method": metodo, "headers": list(headers), "query_string": query},
        entrada.get, send,
    )
    return enviados


class OperabilidadTests(unittest.IsolatedAsyncioTestCase):
    async def test_arranque_registra_agente_modelo_y_ejecutable(self):
        with tempfile.TemporaryDirectory() as directorio:
            raiz = Path(directorio)
            ejecutable = raiz / "llama-server"
            modelo = raiz / "modelo.gguf"
            ejecutable.touch()
            modelo.touch()
            agente = Agente("uno", modelo, {})
            configuracion = ConfiguracionChat(
                ejecutable, 8080, 5, (agente,), directorio_logs=raiz / "logs",
            )
            proceso = ProcesoFalso()
            proceso.stdout = asyncio.StreamReader()
            proceso.stdout.feed_data(b"linea del motor\n")
            proceso.stdout.feed_eof()
            motor = MotorChat()
            with patch.object(motor, "_puerto_ocupado", return_value=False), patch.object(
                motor, "_esperar_listo", new_callable=AsyncMock,
            ), patch(
                "app.servicios.motor_chat.asyncio.create_subprocess_exec",
                new_callable=AsyncMock, return_value=proceso,
            ), self.assertLogs("servidor", level="INFO") as logs:
                try:
                    await motor.preparar(configuracion, agente)
                finally:
                    await motor.cerrar()
            registro = (raiz / "logs" / "llama-server.log").read_text(encoding="utf-8")
            self.assertIn("agente=uno", registro)
            self.assertIn(str(modelo), registro)
            self.assertIn(str(ejecutable), registro)
            self.assertIn("linea del motor", registro)
            self.assertTrue(any("Iniciando llama-server para agente=uno" in linea for linea in logs.output))

    async def test_listado_mcp_requiere_api_key_configurada(self):
        with patch("app.rutas.mcp.config.API_KEY", None), patch(
            "app.rutas.mcp.servicio.gestor.listar", new_callable=AsyncMock,
        ) as listar:
            estado, cuerpo = await rutas_mcp.servidores_mcp(None)
        self.assertEqual(estado, 503)
        self.assertIn("API_KEY", cuerpo["error"]["message"])
        listar.assert_not_awaited()

        with patch("app.rutas.mcp.config.API_KEY", "clave"), patch(
            "app.rutas.mcp.servicio.gestor.listar", new_callable=AsyncMock, return_value=[],
        ) as listar:
            estado, cuerpo = await rutas_mcp.servidores_mcp(None)
        self.assertEqual((estado, cuerpo), (200, {"servidores": []}))
        listar.assert_awaited_once()

    async def test_api_key_protege_rutas_y_deja_salud_publica(self):
        router = Enrutador()

        @router.get("/health")
        async def salud(solicitud_http):
            return 200, {"status": "ok"}

        @router.get("/private")
        async def privado(solicitud_http):
            return 200, {"private": True}

        aplicacion = Aplicacion(router, AsyncMock(), clave_api="secreta")
        self.assertEqual((await solicitud(aplicacion, "GET", "/health"))[0]["status"], 200)
        sin_clave = await solicitud(aplicacion, "GET", "/private")
        self.assertEqual(sin_clave[0]["status"], 401)
        clave_invalida = await solicitud(
            aplicacion, "GET", "/private", headers=((b"authorization", b"Bearer otra"),),
        )
        self.assertEqual(clave_invalida[0]["status"], 401)
        autorizado = await solicitud(
            aplicacion, "GET", "/private",
            headers=((b"authorization", b"Bearer secreta"),),
        )
        self.assertEqual(autorizado[0]["status"], 200)

    async def test_catalogo_gguf_y_rutas_de_estado_motor(self):
        with tempfile.TemporaryDirectory() as directorio:
            raiz = Path(directorio)
            (raiz / "modelo.gguf").write_bytes(b"gguf")
            agente = Agente("uno", raiz / "modelo.gguf", {"temperature": 0.4})
            configuracion = ConfiguracionChat(
                Path("llama-server.exe"), 8080, 5, (agente,),
                directorio_modelos=raiz, cache_modelos_segundos=0,
            )
            motor = AsyncMock()
            motor.estado = Mock(return_value={"activo": True, "listo": True, "agente": "uno"})
            motor.detener.return_value = True
            with patch("app.servicios.agentes.cargar_configuracion", return_value=configuracion), patch(
                "app.servicios.sistema.motor", motor,
            ):
                enviados = await solicitud(app, "GET", "/models")
                self.assertEqual(enviados[0]["status"], 200)
                self.assertEqual(json.loads(enviados[1]["body"])["modelos"][0]["tamano_bytes"], 4)
                estado = await solicitud(app, "GET", "/engine/status")
                self.assertEqual(json.loads(estado[1]["body"])["listo"], True)
                detenido = await solicitud(app, "POST", "/engine/stop", {})
                self.assertEqual(json.loads(detenido[1]["body"])["mensaje"], "Motor detenido.")
                motor.detener.assert_awaited_once()

    async def test_precarga_de_agente_delega_al_motor(self):
        agente = Agente("uno", Path("modelo.gguf"), {})
        configuracion = ConfiguracionChat(Path("llama-server.exe"), 8080, 5, (agente,))
        motor = AsyncMock()
        motor.estado = Mock(return_value={"activo": True, "listo": True})
        with patch("app.servicios.agentes.cargar_configuracion", return_value=configuracion), patch(
            "app.servicios.sistema.motor", motor,
        ):
            enviados = await solicitud(app, "POST", "/agents/uno/start", {})
        self.assertEqual(enviados[0]["status"], 200)
        motor.reservar.assert_awaited_once_with(configuracion, agente)
        motor.liberar.assert_awaited_once()

    async def test_timeout_de_inactividad_se_emite_como_evento_sse(self):
        agente = Agente("uno", Path("modelo.gguf"), {})
        configuracion = ConfiguracionChat(Path("llama-server.exe"), 8080, 5, (agente,))
        motor = AsyncMock()
        motor.liberar = AsyncMock()

        class Flujo(httpx.AsyncByteStream):
            async def __aiter__(self):
                raise httpx.ReadTimeout("sin datos")
                yield b""

        respuesta = httpx.Response(
            200, headers={"content-type": "text/event-stream"}, stream=Flujo(),
        )
        motor.enviar.return_value = respuesta
        with patch("app.servicios.chat.motor", motor), patch(
            "app.servicios.agentes.cargar_configuracion", return_value=configuracion,
        ):
            resultado = await completar_chat(
                "uno", [{"role": "user", "content": "hola"}], True,
            )
            eventos = [evento async for evento in resultado.eventos]
            await resultado.finalizar()
        cuerpo = b"".join(eventos)
        self.assertIn(b"llama-server excedi", cuerpo)
        motor.liberar.assert_awaited_once()

    async def test_resumen_de_logs_reconoce_timing_y_fallback_flash(self):
        timing = (
            "0.47.988.144 I slot print_timing: id 0 | prompt eval time = "
            "1149.47 ms / 11 tokens (104.50 ms per token, 9.57 tokens per second)"
        )
        fallback = (
            "0.34.978.666 W resolve_fused_ops: layer 3 is assigned to device ROCm0 "
            "but Flash Attention over K/V rows is assigned to device CPU (usually due to missing support)"
        )
        self.assertEqual(resumir_linea(timing), "Lectura del contexto: 9.57 tokens/s (11 tokens)")
        self.assertIn("ROCm0", resumir_linea(fallback))
        self.assertIn("CPU", resumir_linea(fallback))

    async def test_volcado_de_logs_rota_archivo_anterior(self):
        with tempfile.TemporaryDirectory() as directorio:
            ruta = Path(directorio) / "llama.log"
            ruta.write_text("x" * 40, encoding="utf-8")
            flujo = asyncio.StreamReader()
            flujo.feed_data(b"linea simple\n")
            flujo.feed_eof()
            await volcar_salida(flujo, ruta, "inicio\n", 20)
            self.assertEqual((ruta.with_name("llama.log.1")).read_text(encoding="utf-8"), "x" * 40)
            self.assertIn("linea simple", ruta.read_text(encoding="utf-8"))

    async def test_motor_estado_y_detencion_sin_proceso_ajeno(self):
        motor = MotorChat()
        proceso = ProcesoFalso()
        motor._proceso = proceso
        motor._listo = True
        self.assertEqual(motor.estado()["pid"], proceso.pid)
        self.assertTrue(await motor.detener())
        self.assertEqual(proceso.returncode, 0)
        self.assertFalse(motor.estado()["activo"])
        await motor.cerrar()


class TimeoutConfiguracionTests(unittest.TestCase):
    def test_plantilla_entorno_refleja_configuracion(self):
        raiz = Path(__file__).resolve().parents[1]
        plantilla = (raiz / ".env.example").read_text(encoding="utf-8")
        variables = {
            linea.partition("=")[0]
            for linea in plantilla.splitlines()
            if linea and not linea.startswith("#")
        }
        codigo = (raiz / "app/nucleo/config.py").read_text(encoding="utf-8")
        leidas = set(re.findall(r'os\.environ\.get\("([^"]+)"', codigo))
        self.assertEqual(variables, leidas)
        self.assertIn("API_KEY=\n", plantilla)

    def test_timeout_de_minutos_se_convierte_a_segundos(self):
        with tempfile.TemporaryDirectory() as directorio:
            agentes = Path(directorio) / "agentes"
            agentes.mkdir()
            (agentes / "uno.yaml").write_text("id: uno\nmodelo: uno\n", encoding="utf-8")
            with patch.object(config, "AGENTES_DIR", agentes), patch.object(
                config, "LLAMA_ROCM_RUNTIME_DIR", None,
            ), patch.object(config, "INFERENCIA_TIMEOUT_MINUTOS", 3):
                self.assertEqual(cargar_configuracion().timeout_inactividad, 180)


class LimiteCuerpoTests(unittest.IsolatedAsyncioTestCase):
    async def solicitud(self, fragmentos, manejador):
        router = Enrutador()
        router.post("/prueba")(manejador)
        receive = AsyncMock(side_effect=fragmentos)
        enviados = []
        aplicacion = Aplicacion(router, AsyncMock())
        await aplicacion.manejar_http(
            {"path": "/prueba", "method": "POST"}, receive, AsyncMock(side_effect=enviados.append),
        )
        return enviados, receive

    async def test_limite_corta_lectura_y_devuelve_error_openai(self):
        async def manejador(solicitud_http):
            return 200, await solicitud_http.json()

        mensajes = [
            {"type": "http.request", "body": b'{"a":', "more_body": True},
            {"type": "http.request", "body": b"12345", "more_body": True},
            {"type": "http.request", "body": b"}"},
        ]
        with patch.object(config, "MAX_CUERPO_BYTES", 9):
            enviados, receive = await self.solicitud(mensajes, manejador)
        self.assertEqual(enviados[0]["status"], 413)
        self.assertEqual(json.loads(enviados[1]["body"])["error"]["code"], 413)
        self.assertEqual(receive.await_count, 2)

    async def test_json_fragmentado_hasta_limite(self):
        async def manejador(solicitud_http):
            return 200, await solicitud_http.json()

        mensajes = [
            {"type": "http.request", "body": b'{"a":', "more_body": True},
            {"type": "http.request", "body": b"1}"},
        ]
        with patch.object(config, "MAX_CUERPO_BYTES", 7):
            enviados, _ = await self.solicitud(mensajes, manejador)
        self.assertEqual(enviados[0]["status"], 200)
        self.assertEqual(json.loads(enviados[1]["body"]), {"a": 1})

    async def test_json_invalido_de_solicitud_es_400(self):
        async def manejador(solicitud_http):
            return 200, await solicitud_http.json()

        enviados, _ = await self.solicitud(
            [{"type": "http.request", "body": b"{"}], manejador,
        )
        self.assertEqual(enviados[0]["status"], 400)
        self.assertEqual(json.loads(enviados[1]["body"])["error"]["code"], 400)

    async def test_json_invalido_interno_es_500(self):
        async def manejador(solicitud_http):
            await solicitud_http.json()
            json.loads("{")

        enviados, _ = await self.solicitud(
            [{"type": "http.request", "body": b"{}"}], manejador,
        )
        self.assertEqual(enviados[0]["status"], 500)
        self.assertEqual(json.loads(enviados[1]["body"])["error"]["code"], 500)
