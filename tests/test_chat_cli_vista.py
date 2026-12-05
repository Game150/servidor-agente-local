import io
import unittest
from unittest.mock import Mock, patch

from rich.console import Console
from rich.panel import Panel
from rich.syntax import Syntax
from rich.table import Table

import chat_cli
from cli.vista import separar_bloques


class VistaTests(unittest.TestCase):
    def test_markdown_largo_no_pierde_ni_duplica_bloques_y_cierra_el_ultimo(self):
        archivo = io.StringIO()
        terminal = Console(file=archivo, force_terminal=False, width=80, height=4)
        texto = "\n\n".join(f"Bloque-{numero:03d}" for numero in range(25))
        texto += "\n\nEl último bloque todavía se está escribiendo"
        with patch("chat_cli.console", terminal):
            salida = chat_cli.SalidaMarkdown()
            for fragmento in (texto[:120], texto[120:400], texto[400:]):
                salida.agregar(fragmento)
            salida.cerrar()
        renderizado = archivo.getvalue()
        for numero in range(25):
            self.assertEqual(renderizado.count(f"Bloque-{numero:03d}"), 1)
        self.assertEqual(renderizado.count("El último bloque todavía se está escribiendo"), 1)

    def test_renderizado_constrain_responde_a_ancho_terminal_y_limita_lectura(self):
        terminal = Console(file=io.StringIO(), width=120, height=8)
        salida = chat_cli.SalidaMarkdown()
        renderizable = salida._renderizar("palabra " * 50)
        ancha = terminal.options.update(width=120)
        estrecha = terminal.options.update(width=42)
        self.assertLessEqual(max(map(len, terminal.render_lines(renderizable, ancha))), 100)
        self.assertLessEqual(max(map(len, terminal.render_lines(renderizable, estrecha))), 42)

    def test_separacion_conserva_bloques_completos_y_retiene_el_incompleto(self):
        markdown = (
            "```python\nprint(1)\n```\n\n"
            "| A | B |\n| - | - |\n| x | y |\n\n"
            "- uno\n\n- dos\n\n"
            "Párrafo que sigue"
        )
        completos, pendiente = separar_bloques(markdown)
        self.assertIn("```python", completos)
        self.assertIn("| x | y |", completos)
        self.assertIn("- dos", completos)
        self.assertEqual(pendiente, "Párrafo que sigue")
        _, codigo_abierto = separar_bloques("```python\nprint(1)\n")
        self.assertEqual(codigo_abierto, "```python\nprint(1)\n")

    def test_cabeceras_y_pie_sin_porcentaje_de_contexto_no_expuesto(self):
        archivo = io.StringIO()
        api = Mock()

        def responder(cuerpo, recibir):
            recibir("respuesta")
            return chat_cli.ResultadoFlujo("respuesta", None, {"prompt_tokens": 40, "total_tokens": 50}, "stop")

        api.completar_stream.side_effect = responder
        cli = chat_cli.ChatCLI(api)
        cli.agente = "agente"
        cli.datos_agente = {"skills": []}
        with patch("chat_cli.console", Console(file=archivo, width=100)):
            cli._enviar_mensaje("pregunta")
        salida = archivo.getvalue()
        self.assertIn("Tú", salida)
        self.assertIn("pregunta", salida)
        self.assertIn("agente", salida)
        self.assertIn("respuesta", salida)
        self.assertIn("50 tokens", salida)
        self.assertNotIn("%", salida)

    def test_aprobacion_usa_syntax_diff(self):
        cli = chat_cli.ChatCLI(None)
        datos = {
            "estado": "aprobacion", "plan": [], "mensajes": [],
            "aprobacion": {"id": "p", "ruta": "archivo", "operacion": "editar", "diff": "+línea\n"},
        }
        terminal = Mock()
        with patch("chat_cli.console", terminal):
            cli._mostrar_sesion(datos)
        paneles = [llamada.args[0] for llamada in terminal.print.call_args_list if isinstance(llamada.args[0], Panel)]
        self.assertEqual(len(paneles), 1)
        self.assertIsInstance(paneles[0].renderable, Syntax)
        self.assertEqual(paneles[0].renderable.code, "+línea\n")
        self.assertTrue(paneles[0].renderable.line_numbers)

    def test_selector_de_agentes_es_tabla_y_acepta_id(self):
        cli = chat_cli.ChatCLI(None)
        cli.agentes = [{"id": "uno"}, {"id": "dos"}]
        terminal = Mock()
        with patch("chat_cli.console", terminal), patch("chat_cli.Prompt.ask", return_value="dos"):
            self.assertEqual(cli._elegir_agente(), "dos")
        tabla = terminal.print.call_args.args[0]
        self.assertIsInstance(tabla, Table)
        self.assertEqual(tabla.row_count, 2)

    def test_errores_y_avisos_comparten_prefijos(self):
        archivo = io.StringIO()
        with patch("chat_cli.console", Console(file=archivo, width=100)):
            chat_cli._error_ui("falló")
            chat_cli._aviso("atención")
        self.assertIn("Error: falló", archivo.getvalue())
        self.assertIn("Aviso: atención", archivo.getvalue())
