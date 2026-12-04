import io
import unittest
from unittest.mock import Mock, patch

from prompt_toolkit import PromptSession
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput
from rich.console import Console

import chat_cli


class InterrupcionTests(unittest.TestCase):
    def preparar(self, fragmento=None, error=KeyboardInterrupt):
        api = Mock()

        def responder(cuerpo, recibir):
            if fragmento is not None:
                recibir(fragmento)
            raise error("interrumpido")

        api.completar_stream.side_effect = responder
        cli = chat_cli.ChatCLI(api)
        cli.agente = "uno"
        cli.datos_agente = {"skills": []}
        cli.mensajes = [{"role": "user", "content": "pregunta"}]
        cli.pendiente = True
        return cli

    def test_interrupcion_con_parcial_permite_mantenerlo(self):
        cli = self.preparar("respuesta parcial")
        salida = io.StringIO()
        with patch("chat_cli.console", Console(file=salida)), patch(
            "chat_cli._preguntar_conservar", return_value=True,
        ) as preguntar:
            cli._enviar_turno()
        self.assertIn("respuesta parcial", salida.getvalue())
        self.assertIn("interrumpida", salida.getvalue())
        self.assertEqual(cli.mensajes[-1], {"role": "assistant", "content": "respuesta parcial"})
        self.assertFalse(cli.pendiente)
        preguntar.assert_called_once()

    def test_interrupcion_con_parcial_descartado_deja_turno_pendiente(self):
        cli = self.preparar("respuesta parcial")
        with patch("chat_cli.console", Console(file=io.StringIO())), patch(
            "chat_cli._preguntar_conservar", return_value=False,
        ) as preguntar:
            cli._enviar_turno()
        self.assertEqual(cli.mensajes, [{"role": "user", "content": "pregunta"}])
        self.assertTrue(cli.pendiente)
        preguntar.assert_called_once()

    def test_interrupcion_sin_texto_no_pregunta_y_deja_turno_pendiente(self):
        cli = self.preparar()
        with patch("chat_cli.console", Console(file=io.StringIO())), patch(
            "chat_cli._preguntar_conservar",
        ) as preguntar:
            cli._enviar_turno()
        self.assertEqual(cli.mensajes, [{"role": "user", "content": "pregunta"}])
        self.assertTrue(cli.pendiente)
        preguntar.assert_not_called()

    def test_error_api_no_cambia_semantica_del_pendiente(self):
        cli = self.preparar("parcial", chat_cli.ErrorCLI)
        with patch("chat_cli.console", Console(file=io.StringIO())), patch(
            "chat_cli._preguntar_conservar",
        ) as preguntar:
            cli._enviar_turno()
        self.assertEqual(cli.mensajes, [{"role": "user", "content": "pregunta"}])
        self.assertTrue(cli.pendiente)
        preguntar.assert_not_called()

    def test_decision_interactiva_usa_una_tecla_sin_enter(self):
        for tecla, esperado in (("m", True), ("d", False)):
            with self.subTest(tecla=tecla), create_pipe_input() as entrada:
                sesion = PromptSession(
                    input=entrada, output=DummyOutput(), key_bindings=chat_cli._teclas_decision(),
                )
                entrada.send_text(tecla)
                self.assertIs(sesion.prompt("¿Mantener o descartar? "), esperado)
