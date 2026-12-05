"""Paleta y símbolos compartidos por las vistas del CLI."""

from rich import box
from rich.theme import Theme

from pygments.style import Style
from pygments.token import Comment, Generic, Keyword, Name, Number, Operator, String, Text

ACENTO = "bold #1976d2"
USUARIO = "#00875f"
ASISTENTE = "bold cyan"
TITULO = "bold"
BORDE_USUARIO = "#767676"
SEPARADOR = "#767676"
ERROR = "bold red"
AVISO = "yellow"
INFORMACION = "#1976d2"
EXITO = "green"
ATENUADO = "#767676"


class TemaCodigo(Style):
    background_color = None
    styles = {
        Text: "#808080",
        Name: "#808080",
        Keyword: "#0087af bold",
        String: "#a16a08",
        Comment: "#767676 italic",
        Number: "#a16a08",
        Operator: "#00875f",
        Generic.Inserted: "#00875f",
        Generic.Deleted: "#d43b3b",
        Generic.Subheading: "#767676",
    }


CODIGO = TemaCodigo
BORDE_CODIGO = ATENUADO
ENCABEZADO_TABLA = "bold"
BORDE_TABLA = ATENUADO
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
    "bottom-toolbar.text": f"noreverse fg:{ATENUADO}",
    "placeholder": f"fg:{ATENUADO}",
}
PT_AYUDA = f"fg:{ATENUADO}"
PT_PLACEHOLDER = [("class:placeholder", "Escribe un mensaje o / para comandos")]
AYUDA_ENTRADA = (
    " Enter enviar · Alt+Enter nueva línea · Tab completar ",
    " Enter enviar · Alt+Enter línea · Tab ",
    " Enter · Alt+Enter · Tab ",
    " Enter · Tab ",
)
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
