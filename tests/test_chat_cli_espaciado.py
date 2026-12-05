import io
from unittest.mock import patch

from rich.console import Console

import chat_cli
from cli import tema
from cli.vista import MarkdownChat, SalidaMarkdown


def test_espaciado_igual_entre_bloques_y_ultimo():
    salida = io.StringIO()
    flujo = SalidaMarkdown(Console(file=salida, width=60))
    for parte in ("uno\n\ndos\n\n", "tres", "\n\ncuatro"):
        flujo.agregar(parte)
    flujo.cerrar()
    lineas = [linea.rstrip() for linea in salida.getvalue().splitlines()]
    assert lineas == ["uno", "", "dos", "", "tres", "", "cuatro"]


def test_espaciado_no_agrega_linea_si_hay_un_solo_bloque():
    salida = io.StringIO()
    flujo = SalidaMarkdown(Console(file=salida))
    flujo.agregar("único")
    flujo.cerrar()
    assert salida.getvalue().strip() == "único"
    assert not salida.getvalue().startswith("\n")


def test_parrafo_normal_y_notificacion_separada():
    consola = Console(file=io.StringIO(), theme=tema.TEMA_RICH)
    fragmentos = list(consola.render(MarkdownChat("texto normal y **negrita**")))
    normal = [s for s in fragmentos if "texto normal" in s.text]
    negrita = [s for s in fragmentos if "negrita" in s.text]
    assert normal and not normal[0].style.bold
    assert negrita and negrita[0].style.bold
    with patch("chat_cli.console", consola):
        chat_cli._aviso("atención")
    assert consola.file.getvalue().startswith("\n")


def test_inicio_no_repite_el_estado():
    cli = chat_cli.ChatCLI(type("API", (), {"base_url": "http://localhost"})())
    cli.agente = "modelo-distinto"
    salida = io.StringIO()
    with patch("chat_cli.console", Console(file=salida)):
        cli._mostrar_inicio()
    assert "servidor-agente-local" in salida.getvalue()
    assert "modelo-distinto" not in salida.getvalue()
