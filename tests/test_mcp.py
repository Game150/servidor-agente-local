import sys
import tempfile
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import yaml

from app.servicios.mcp import ErrorMCP, GestorMCP, cargar_servidores


class ElementoFalso:
    def __init__(self, nombre):
        self.nombre = nombre

    def model_dump(self, mode="python"):
        return {"name": self.nombre}


class SesionFalsa:
    def __init__(self, lectura, escritura):
        self.cerrada = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        self.cerrada = True

    async def initialize(self):
        return None

    async def send_ping(self):
        return None

    async def list_tools(self, cursor=None):
        return SimpleNamespace(tools=[ElementoFalso("buscar")], nextCursor=None)

    async def list_resources(self, cursor=None):
        return SimpleNamespace(resources=[ElementoFalso("file:///nota")], nextCursor=None)

    async def list_prompts(self, cursor=None):
        return SimpleNamespace(prompts=[ElementoFalso("resumir")], nextCursor=None)

    async def call_tool(self, name, arguments):
        return SimpleNamespace(model_dump=lambda mode="python": {"name": name, "arguments": arguments})

    async def read_resource(self, uri):
        return SimpleNamespace(model_dump=lambda mode="python": {"uri": str(uri)})

    async def get_prompt(self, name, arguments):
        return SimpleNamespace(model_dump=lambda mode="python": {"name": name, "arguments": arguments})


class MCPTests(unittest.IsolatedAsyncioTestCase):
    async def test_stdio_sdk_real_lista_ejecuta_y_desconecta(self):
        programa = """
from mcp.server.fastmcp import FastMCP

servidor = FastMCP("prueba-local")

@servidor.tool()
def sumar(a: int, b: int) -> str:
    return str(a + b)

servidor.run(transport="stdio")
"""
        with tempfile.TemporaryDirectory() as directorio:
            ruta = Path(directorio) / "mcp.yaml"
            ruta.write_text(
                yaml.safe_dump({
                    "servidores": [{
                        "id": "prueba-local",
                        "command": sys.executable,
                        "args": ["-u", "-c", programa],
                    }],
                }),
                encoding="utf-8",
            )
            with patch("app.servicios.mcp.config.MCP_CONFIG_PATH", ruta):
                gestor = GestorMCP()
                try:
                    self.assertEqual(
                        await gestor.conectar("prueba-local"),
                        {"id": "prueba-local", "conectado": True},
                    )
                    herramientas = await gestor.herramientas("prueba-local")
                    self.assertIn("sumar", [herramienta["name"] for herramienta in herramientas])

                    resultado = await gestor.ejecutar_herramienta(
                        "prueba-local", "sumar", {"a": 20, "b": 22},
                    )
                    self.assertFalse(resultado.get("isError", False))
                    self.assertEqual(resultado["content"][0]["text"], "42")

                    self.assertEqual(
                        await gestor.desconectar("prueba-local"),
                        {"id": "prueba-local", "conectado": False},
                    )
                    self.assertEqual(
                        await gestor.listar(),
                        [{"id": "prueba-local", "conectado": False}],
                    )
                finally:
                    await gestor.cerrar()

    async def test_configuracion_conexion_descubrimiento_y_cierre(self):
        with tempfile.TemporaryDirectory() as directorio:
            ruta = Path(directorio) / "mcp.yaml"
            ruta.write_text(
                "servidores:\n  - id: notas\n    command: python\n    args: [server.py]\n",
                encoding="utf-8",
            )
            self.assertEqual(cargar_servidores(ruta)["notas"].argumentos, ("server.py",))

            @asynccontextmanager
            async def stdio_falso(parametros):
                self.assertEqual(parametros.command, "python")
                yield object(), object()

            with patch("app.servicios.mcp.config.MCP_CONFIG_PATH", ruta), patch(
                "app.servicios.mcp.stdio_client", stdio_falso,
            ), patch("app.servicios.mcp.ClientSession", SesionFalsa):
                gestor = GestorMCP()
                self.assertEqual(await gestor.conectar("notas"), {"id": "notas", "conectado": True})
                self.assertEqual(await gestor.herramientas("notas"), [{"name": "buscar"}])
                self.assertEqual(await gestor.recursos("notas"), [{"name": "file:///nota"}])
                self.assertEqual(await gestor.prompts("notas"), [{"name": "resumir"}])
                self.assertEqual(
                    await gestor.ejecutar_herramienta("notas", "buscar", {"q": "x"}),
                    {"name": "buscar", "arguments": {"q": "x"}},
                )
                self.assertEqual(
                    await gestor.leer_recurso("notas", "file:///nota"),
                    {"uri": "file:///nota"},
                )
                self.assertEqual(
                    await gestor.obtener_prompt("notas", "resumir", {}),
                    {"name": "resumir", "arguments": {}},
                )
                self.assertTrue((await gestor.listar())[0]["conectado"])
                await gestor.cerrar()
                self.assertFalse((await gestor.listar())[0]["conectado"])

    async def test_rechaza_servidor_no_registrado_y_llamadas_desconectadas(self):
        with patch("app.servicios.mcp.config.MCP_CONFIG_PATH", Path("ruta-inexistente.yaml")):
            gestor = GestorMCP()
            with self.assertRaisesRegex(ErrorMCP, "no está registrado"):
                await gestor.conectar("desconocido")
            with self.assertRaisesRegex(ErrorMCP, "no está conectado"):
                await gestor.herramientas("desconocido")
