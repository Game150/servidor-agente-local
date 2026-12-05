"""Paleta y símbolos compartidos por las vistas del CLI."""

from rich import box
from rich.theme import Theme

from pygments.style import Style
from pygments.token import Comment, Generic, Keyword, Name, Number, Operator, String, Text

ACENTO = "bold #1976d2"
USUARIO = "green"
ASISTENTE = "bold cyan"
TITULO = "bold"
BORDE_USUARIO = "green"
SEPARADOR = "dim"
ERROR = "bold red"
AVISO = "yellow"
INFORMACION = "#1976d2"
EXITO = "green"
ATENUADO = "dim"


class TemaCodigo(Style):
    background_color = None
    styles = {
        Text: "#808080",
        Name: "#808080",
        Keyword: "#0087af bold",
        String: "#875f00",
        Comment: "#767676 italic",
        Number: "#875f00",
        Operator: "#00875f",
        Generic.Inserted: "#00875f",
        Generic.Deleted: "#d43b3b",
        Generic.Subheading: "#767676",
    }


CODIGO = TemaCodigo
BORDE_CODIGO = "dim"
ENCABEZADO_TABLA = "bold"
BORDE_TABLA = "dim"
OPCIONES_TABLA = {
    "box": box.ROUNDED,
    "border_style": BORDE_TABLA,
    "header_style": ENCABEZADO_TABLA,
    "expand": False,
}
BORDE = box.ROUNDED
BORDE_SIMPLE = box.ASCII
SIMBOLOS = {
    "error": ("✗", "[x]"), "aviso": ("!", "[!]"),
    "informacion": ("i", "[i]"), "exito": ("✓", "[ok]"),
    "asistente": ("◆", "*"),
}
MARCO = ("╭", "╮", "╰", "╯", "─", "│")
MARCO_SIMPLE = ("+", "+", "+", "+", "-", "|")
PT_ESTILOS = {
    "bottom-toolbar": "noreverse",
    "bottom-toolbar.text": "noreverse fg:ansibrightblack",
    "placeholder": "fg:ansibrightblack",
}
PT_AYUDA = "fg:ansibrightblack"
SEPARACION = " · "
SEPARACION_SIMPLE = " . "
TEMA_RICH = Theme({
    "markdown.paragraph": "not bold",
    "markdown.text": "not bold",
    "markdown.code": "reverse",
    "markdown.block_quote": ATENUADO,
    "markdown.list": ACENTO,
    "markdown.item.number": ACENTO,
    "markdown.h1": TITULO,
    "markdown.h2": ACENTO,
    "markdown.h3": ASISTENTE,
    "markdown.table.header": ENCABEZADO_TABLA,
})


def simbolo(nombre, simple=False):
    return SIMBOLOS[nombre][int(simple)]


def borde(simple=False):
    return BORDE_SIMPLE if simple else BORDE
