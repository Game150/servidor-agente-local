import asyncio
import json
import unittest
from pathlib import Path
from unittest.mock import patch

from app.main import app
from app.servicios.configuracion_chat import Agente, ConfiguracionChat


class CatalogoTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.agentes = (
            Agente("uno", Path("modelos") / "qwen.gguf", {"temperature": 0.7}),
            Agente("dos", Path("otro") / "modelo.gguf", {"max_tokens": 64}),
        )
        self.config = ConfiguracionChat(Path("servidor.exe"), 8080, 5, self.agentes)

    async def consultar(self, ruta):
        enviados = []

        async def send(mensaje):
            enviados.append(mensaje)

        await app.manejar_http({"path": ruta, "method": "GET"}, asyncio.Queue().get, send)
        return enviados[0]["status"], json.loads(enviados[1]["body"])

    async def test_listados_y_consultas_comparten_los_mismos_ids(self):
        with patch("app.servicios.agentes.cargar_configuracion", return_value=self.config):
            estado_agentes, agentes = await self.consultar("/agents")
            estado_modelos, modelos = await self.consultar("/v1/models")
            self.assertEqual(estado_agentes, 200)
            self.assertEqual(estado_modelos, 200)
            self.assertEqual(agentes, {
                "total": 2,
                "agentes": [
                    {
                        "id": "uno", "modelo": "qwen.gguf", "parametros": {"temperature": 0.7},
                        "skills": [], "forzar_parametros": False,
                    },
                    {
                        "id": "dos", "modelo": "modelo.gguf", "parametros": {"max_tokens": 64},
                        "skills": [], "forzar_parametros": False,
                    },
                ],
            })
            self.assertEqual(modelos, {
                "object": "list",
                "data": [
                    {"id": "uno", "object": "model", "created": 0, "owned_by": "servidor-agente-local"},
                    {"id": "dos", "object": "model", "created": 0, "owned_by": "servidor-agente-local"},
                ],
            })
            for agente, modelo in zip(agentes["agentes"], modelos["data"]):
                with self.subTest(id=agente["id"]):
                    self.assertEqual(await self.consultar(f"/agents/{agente['id']}"), (200, agente))
                    self.assertEqual(await self.consultar(f"/v1/models/{modelo['id']}"), (200, modelo))

    async def test_id_desconocido_devuelve_404(self):
        with patch("app.servicios.agentes.cargar_configuracion", return_value=self.config):
            for ruta in ("/agents/ausente", "/v1/models/ausente"):
                with self.subTest(ruta=ruta):
                    estado, cuerpo = await self.consultar(ruta)
                    self.assertEqual(estado, 404)
                    self.assertIn("message", cuerpo["error"])

    async def test_configuracion_invalida_devuelve_503_en_todas_las_rutas(self):
        rutas = ("/agents", "/agents/uno", "/v1/models", "/v1/models/uno")
        with patch("app.servicios.agentes.cargar_configuracion", side_effect=ValueError("inválida")):
            with self.assertLogs("servidor", level="ERROR"):
                for ruta in rutas:
                    with self.subTest(ruta=ruta):
                        estado, cuerpo = await self.consultar(ruta)
                        self.assertEqual(estado, 503)
                        self.assertEqual(
                            cuerpo["error"]["message"], "No se pudo cargar la configuración de chat.",
                        )
