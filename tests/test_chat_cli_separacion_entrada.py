import io
from unittest.mock import patch

from rich.console import Console

import chat_cli
from cli import demo_visual


def test_chat_separa_texto_anterior_del_recuadro():
    salida = io.StringIO()
    consola = Console(file=salida)
    consola.print("Respuesta anterior")
    with patch("chat_cli.console", consola), patch(
        "chat_cli._es_terminal", return_value=True,
    ), patch("chat_cli._enmarcar_sesion"), patch("chat_cli.PromptSession") as sesion:
        sesion.return_value.prompt.side_effect = lambda *args, **kwargs: salida.getvalue()
        texto = chat_cli.ChatCLI(None)._leer_entrada()
    assert texto == "Respuesta anterior\n\n"


def test_demo_separa_texto_anterior_de_entrada():
    salida = io.StringIO()
    consola = Console(file=salida)
    consola.print("Información anterior")
    with patch("chat_cli.console", consola), patch("chat_cli._es_terminal", return_value=False):
        demo_visual.mostrar_entrada(chat_cli.ChatCLI(None), False)
    assert "Información anterior\n\nEntrada simulada:" in salida.getvalue()
