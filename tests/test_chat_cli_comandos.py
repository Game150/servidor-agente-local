import io
import unittest
from unittest.mock import patch

from rich.console import Console

import chat_cli


class ComandosTests(unittest.TestCase):
    def test_todos_los_alias_invocan_el_mismo_manejador(self):
        cli = chat_cli.ChatCLI(None)
        for comando in chat_cli.COMANDOS:
            with self.subTest(comando=comando.nombre):
                with patch.object(cli, comando.manejador, return_value=True) as manejar:
                    for nombre in (comando.nombre, *comando.alias):
                        self.assertTrue(cli._comando(nombre + " argumento"))
                    self.assertEqual(manejar.call_count, 1 + len(comando.alias))
                    for llamada in manejar.call_args_list:
                        self.assertEqual(llamada.args, ("argumento",))

    def test_ayuda_lista_todos_los_comandos_y_alias(self):
        salida = io.StringIO()
        with patch("chat_cli.console", Console(file=salida, width=200)):
            chat_cli.ChatCLI._ayuda()
        for comando in chat_cli.COMANDOS:
            for nombre in (comando.nombre, *comando.alias):
                with self.subTest(nombre=nombre):
                    self.assertIn(nombre, salida.getvalue())

    def test_sugerencia_incluye_alias(self):
        salida = io.StringIO()
        with patch("chat_cli.console", Console(file=salida, width=200)):
            chat_cli.ChatCLI(None)._comando("/ayud")
        self.assertIn("/ayuda", salida.getvalue())
