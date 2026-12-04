"""Paleta y símbolos compartidos por las vistas del CLI."""

from rich import box

ACENTO = "bold blue"
USUARIO = "green"
ASISTENTE = "bold cyan"
TITULO = "bold"
BORDE_USUARIO = "green"
SEPARADOR = "dim"
ERROR = "bold red"
AVISO = "yellow"
INFORMACION = "blue"
EXITO = "green"
ATENUADO = "dim"
CODIGO = "monokai"
BORDE = box.ROUNDED
BORDE_SIMPLE = box.ASCII
SIMBOLOS = {
    "error": ("✗", "[x]"), "aviso": ("⚠", "[!]"),
    "informacion": ("ℹ", "[i]"), "exito": ("✓", "[ok]"),
    "asistente": ("◆", "*"),
}
MARCO = ("╭", "╮", "╰", "╯", "─", "│")
MARCO_SIMPLE = ("+", "+", "+", "+", "-", "|")


def simbolo(nombre, simple=False):
    return SIMBOLOS[nombre][int(simple)]


def borde(simple=False):
    return BORDE_SIMPLE if simple else BORDE
