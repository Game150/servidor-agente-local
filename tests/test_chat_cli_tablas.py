import io
from unittest.mock import patch

from rich.console import Console
from rich.table import Table

import chat_cli
from cli import tema


def test_tabla_de_agentes_usa_estilo_compacto_y_conserva_seleccion():
    cli = chat_cli.ChatCLI(None)
    cli.agentes = [{"id": "uno"}, {"id": "dos"}]
    salida = io.StringIO()
    consola = Console(file=salida, force_terminal=True, color_system=None, width=80)
    with patch("chat_cli.console", consola), patch("chat_cli.Prompt.ask", return_value="2"):
        assert cli._elegir_agente() == "dos"
    assert "╭" in salida.getvalue()
    assert max(map(len, salida.getvalue().splitlines())) < 80


def test_tema_tabla_configura_borde_y_cabecera():
    tabla = Table(**tema.OPCIONES_TABLA)
    assert tabla.box == tema.BORDE
    assert tabla.border_style == tema.BORDE_TABLA
    assert tabla.header_style == tema.ENCABEZADO_TABLA
    assert not tabla.expand
