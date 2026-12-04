import io
from unittest.mock import patch

from rich.console import Console

import chat_cli


def test_notificaciones_simples_y_estado_sin_barras():
    salida = io.StringIO()
    cli = chat_cli.ChatCLI(None, simple=True)
    cli.agente = "uno"
    with patch("chat_cli.console", Console(file=salida, width=100)), patch(
        "chat_cli._es_terminal", return_value=False,
    ):
        chat_cli._error_ui("fallo")
        chat_cli._aviso("atención")
        chat_cli._informacion("dato")
        chat_cli._exito("hecho")
        estado = cli._barra_estado()
    for simbolo in ("[x]", "[!]", "[i]", "[ok]"):
        assert simbolo in salida.getvalue()
    assert "|" not in estado and "uno" in estado
