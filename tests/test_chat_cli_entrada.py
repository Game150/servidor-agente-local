import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from prompt_toolkit import PromptSession
from prompt_toolkit.completion import CompleteEvent
from prompt_toolkit.document import Document
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput

import chat_cli


class EntradaTests(unittest.TestCase):
    def test_completa_comandos_y_argumentos_cargados(self):
        cli = chat_cli.ChatCLI(None)
        cli.agentes = [{"id": "modelo-uno"}]
        cli.catalogo_skills = {"memoria": {}, "web": {}}
        cli.workspaces = [{"id": "proyecto"}]
        completador = chat_cli.CompletadorCLI(cli)
        casos = {
            "/ayu": "/ayuda",
            "/agente mod": "modelo-uno",
            "/habilidades me": "memoria",
            "/espacio pro": "proyecto",
            "/sesion abr": "abrir",
        }
        for texto, esperado in casos.items():
            with self.subTest(texto=texto):
                resultados = list(completador.get_completions(Document(texto), CompleteEvent()))
                self.assertIn(esperado, [item.text for item in resultados])

    def test_sin_tty_usa_prompt_ask(self):
        with patch("chat_cli._es_terminal", return_value=False), patch(
            "chat_cli.Prompt.ask", return_value="hola",
        ) as preguntar:
            self.assertEqual(chat_cli.ChatCLI(None)._leer_entrada(), "hola")
        preguntar.assert_called_once()

    def test_historial_persistente_y_errores_de_acceso_silenciosos(self):
        with tempfile.TemporaryDirectory() as directorio:
            ruta = Path(directorio) / "datos" / "historial"
            historial = chat_cli.HistorialSeguro(str(ruta))
            historial.store_string("primera\nsegunda")
            self.assertEqual(list(chat_cli.HistorialSeguro(str(ruta)).load_history_strings()), [
                "primera\nsegunda",
            ])
            with patch.object(Path, "mkdir", side_effect=PermissionError):
                historial.store_string("no se guarda")
            with patch("chat_cli.FileHistory.load_history_strings", side_effect=PermissionError):
                self.assertEqual(list(historial.load_history_strings()), [])

    def test_enter_alt_enter_y_pegado_multilinea(self):
        with create_pipe_input() as entrada:
            sesion = PromptSession(
                input=entrada, output=DummyOutput(), multiline=True,
                key_bindings=chat_cli._teclas_entrada(),
            )
            entrada.send_text("primera\x1b\rsegunda\x1b[200~\npegada\ncompleta\x1b[201~\r")
            self.assertEqual(sesion.prompt("> "), "primera\nsegunda\npegada\ncompleta")

    def test_ctrl_c_limpia_y_ctrl_d_pide_confirmacion(self):
        cli = chat_cli.ChatCLI(Mock(base_url="http://localhost"))
        cli.mensajes = [{"role": "user", "content": "hola"}]
        with patch.object(cli, "_cargar_agentes", return_value=[{"id": "uno"}]), patch.object(
            cli, "_elegir_agente", return_value="uno",
        ), patch.object(cli, "_cargar_datos_agente"), patch.object(cli, "_actualizar_skills"), patch.object(
            cli, "_leer_entrada", side_effect=[KeyboardInterrupt(), EOFError(), EOFError()],
        ), patch.object(cli, "_confirmar", side_effect=[False, True]) as confirmar:
            cli.ejecutar()
        self.assertEqual(confirmar.call_count, 2)
        self.assertEqual(cli.mensajes, [{"role": "user", "content": "hola"}])

    def test_no_color_aplica_a_la_sesion_interactiva(self):
        with patch("chat_cli._es_terminal", return_value=True), patch.dict(
            "os.environ", {"NO_COLOR": ""}, clear=True,
        ), patch("chat_cli.PromptSession") as sesion:
            sesion.return_value.prompt.return_value = "hola"
            self.assertEqual(chat_cli.ChatCLI(None)._leer_entrada(), "hola")
        self.assertEqual(sesion.call_args.kwargs["color_depth"], chat_cli.ColorDepth.DEPTH_1_BIT)

    def test_barra_refleja_estado_actual(self):
        cli = chat_cli.ChatCLI(None)
        cli.agente = "uno"
        cli.datos_agente = {"skills": ["web"]}
        cli.workspace_id = "repo"
        cli.sesion_id = "sesion-1"
        cli.ultimo_uso = {"total_tokens": 23}
        for texto in ("uno", "web", "repo", "sesion-1", "23"):
            self.assertIn(texto, cli._barra_estado())
