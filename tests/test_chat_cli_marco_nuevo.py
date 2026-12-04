import io
from unittest.mock import patch

from prompt_toolkit import PromptSession
from prompt_toolkit.data_structures import Size
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output.vt100 import Vt100_Output
from prompt_toolkit.output import DummyOutput

from cli.entrada import _enmarcar_sesion, _teclas_entrada
from cli import demo_visual, aplicacion


def test_recuadro_muestra_agente_ayuda_y_placeholder():
    pantalla = io.StringIO()
    with create_pipe_input() as entrada:
        sesion = PromptSession(
            input=entrada, output=Vt100_Output(pantalla, lambda: Size(rows=24, columns=80), enable_cpr=False),
            multiline=True, key_bindings=_teclas_entrada(), placeholder="Escribe un mensaje o / para comandos",
        )
        _enmarcar_sesion(sesion, lambda: "Mi agente")
        entrada.send_text("\r")
        assert sesion.prompt("> ") == ""
    texto = pantalla.getvalue()
    assert "Mi agente" in texto
    assert "Escribe un mensaje o / para comandos" in texto
    assert "Alt+Enter" in texto


def test_demo_real_completa_la_entrada_sin_esperar_usuario():
    def crear_sesion(**kwargs):
        return PromptSession(output=DummyOutput(), **kwargs)

    cli = aplicacion.ChatCLI(None)
    cli.agente = "Demo"
    with patch("cli.demo_visual.PromptSession", side_effect=crear_sesion), patch(
        "cli.demo_visual.aplicacion._es_terminal", return_value=True,
    ), patch.dict("os.environ", {}, clear=True):
        demo_visual.mostrar_entrada(cli, False)
