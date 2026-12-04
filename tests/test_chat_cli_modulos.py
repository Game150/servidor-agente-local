import ast
import io
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from rich.console import Console

import chat_cli
from cli import cliente_api


class ModulosTests(unittest.TestCase):
    def test_punto_de_entrada_reexporta_y_respeta_parche_de_console(self):
        self.assertIs(chat_cli.ClienteAPI, cliente_api.ClienteAPI)
        self.assertIs(chat_cli.construir_solicitud, cliente_api.construir_solicitud)
        salida = io.StringIO()
        with patch("chat_cli.console", Console(file=salida)):
            self.assertTrue(chat_cli.ChatCLI(None)._comando("/nuevo"))
        self.assertIn("Conversación nueva.", salida.getvalue())

    def test_script_sigue_exponiendo_ayuda(self):
        raiz = Path(__file__).resolve().parents[1]
        resultado = subprocess.run(
            [sys.executable, str(raiz / "chat_cli.py"), "--help"],
            cwd=raiz, capture_output=True, text=True, timeout=10,
        )
        self.assertEqual(resultado.returncode, 0, resultado.stderr)
        self.assertIn("--server", resultado.stdout)
        self.assertIn("--agent", resultado.stdout)

    def test_funciones_del_paquete_no_superan_60_lineas(self):
        raiz = Path(__file__).resolve().parents[1]
        for ruta in [raiz / "chat_cli.py", *(raiz / "cli").glob("*.py")]:
            arbol = ast.parse(ruta.read_text(encoding="utf-8"))
            for nodo in ast.walk(arbol):
                if isinstance(nodo, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    with self.subTest(archivo=ruta.name, funcion=nodo.name):
                        self.assertLessEqual(nodo.end_lineno - nodo.lineno + 1, 60)
