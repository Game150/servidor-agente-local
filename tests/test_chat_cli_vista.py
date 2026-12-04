import io
import unittest
from unittest.mock import Mock, patch

from rich.console import Console
from rich.panel import Panel
from rich.syntax import Syntax
from rich.table import Table

import chat_cli


class VistaTests(unittest.TestCase):
    def test_markdown_largo_no_se_recorta_al_finalizar(self):
        archivo = io.StringIO()
        terminal = Console(file=archivo, force_terminal=True, color_system=None, width=80, height=4)
        texto = "\n\n".join(f"Linea-{numero:03d}" for numero in range(25))
        with patch("chat_cli.console", terminal):
            salida = chat_cli.SalidaMarkdown()
            salida.agregar(texto)
            self.assertEqual(salida.vivo.vertical_overflow, "visible")
            inicio_final = len(archivo.getvalue())
            salida.cerrar()
        final = archivo.getvalue()[inicio_final:]
        self.assertIn("Linea-000", final)
        self.assertIn("Linea-024", final)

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
