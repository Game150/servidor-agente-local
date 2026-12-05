"""Renderizado de respuestas Markdown."""

from markdown_it import MarkdownIt
from rich.constrain import Constrain
from rich.live import Live
from rich.markdown import Markdown, CodeBlock, TableElement, BlockQuote
from rich.panel import Panel
from rich.rule import Rule
from rich.segment import Segment
from rich.syntax import Syntax
from rich.table import Table
from rich.text import Text

from cli import tema


class CodigoChat(CodeBlock):
    def __rich_console__(self, console, options):
        code = str(self.text).rstrip()
        syntax = Syntax(code, self.lexer_name, theme=self.theme, word_wrap=True)
        ancho = min(options.max_width, max(12, max(map(len, code.splitlines()), default=0) + 4))
        yield Panel(
            syntax, title=self.lexer_name, title_align="left", width=ancho,
            box=tema.borde(options.ascii_only), border_style=tema.BORDE_CODIGO,
        )


class TablaChat(TableElement):
    def __rich_console__(self, console, options):
        tabla = Table(**{**tema.OPCIONES_TABLA, "box": tema.borde(options.ascii_only)})
        if self.header is not None and self.header.row is not None:
            for columna in self.header.row.cells:
                tabla.add_column(columna.content.copy())
        if self.body is not None:
            for fila in self.body.rows:
                tabla.add_row(*(celda.content for celda in fila.cells))
        yield tabla


class CitaChat(BlockQuote):
    def __rich_console__(self, console, options):
        linea = tema.MARCO_SIMPLE[5] if options.ascii_only else tema.MARCO[5]
        opciones = options.update(width=max(1, options.max_width - 2))
        for segmentos in console.render_lines(self.elements, opciones, style=self.style):
            yield Segment(linea + " ", self.style)
            yield from segmentos
            yield Segment.line()


class MarkdownChat(Markdown):
    elements = {
        **Markdown.elements, "fence": CodigoChat, "code_block": CodigoChat,
        "table_open": TablaChat, "blockquote_open": CitaChat,
    }


def mostrar_usuario(consola, texto):
    simple = not consola.is_terminal or consola.no_color or getattr(consola, "simple", False)
    consola.print()
    linea = tema.MARCO_SIMPLE[4] if simple else tema.MARCO[4]
    consola.print(Rule(style=tema.SEPARADOR, characters=linea), width=min(consola.width, 100))
    if simple:
        consola.print(Text("Tú", style=tema.USUARIO))
        consola.print(Text(texto))
        return
    consola.print(Panel(
        Text(texto), title=Text("Tú", style=tema.USUARIO), title_align="left",
        border_style=tema.BORDE_USUARIO, box=tema.borde(), width=min(consola.width, 100),
    ))


def mostrar_encabezado(consola, nombre):
    simple = not consola.is_terminal or consola.no_color or getattr(consola, "simple", False)
    simbolo = tema.simbolo("asistente", simple)
    consola.print(Text(f"\n{simbolo} {nombre}", style=tema.ASISTENTE))


def mostrar_pie(consola, duracion, tokens):
    detalle = f"{tokens} tokens" if type(tokens) is int else "tokens no disponibles"
    consola.print(Text(f"{duracion:.1f} s  ·  {detalle}", style=tema.ATENUADO), highlight=False)


class SalidaMarkdown:
    """Publica bloques completos y mantiene vivo solamente el bloque actual."""

    def __init__(self, consola):
        self._consola = consola
        self.texto = ""
        self.pendiente = ""
        self.vivo = None
        self._publicado = False

    def agregar(self, fragmento):
        self.texto += fragmento
        self.pendiente += fragmento
        completos, self.pendiente = separar_bloques(self.pendiente)
        if completos:
            self._detener_vivo()
            self._imprimir(completos)
        self._actualizar_vivo()

    def _renderizar(self, texto):
        return Constrain(MarkdownChat(texto, code_theme=tema.CODIGO), 100)

    def _actualizar_vivo(self):
        if not self.pendiente or not self._consola.is_terminal or self._consola.no_color:
            return
        renderizado = self._renderizar(self.pendiente)
        opciones = self._consola.options.update(width=min(self._consola.width, 100))
        if len(self._consola.render_lines(renderizado, opciones)) >= self._consola.height - 1:
            self._detener_vivo()
            return
        if self.vivo is None:
            self.vivo = Live(
                renderizado, console=self._consola, refresh_per_second=8,
                vertical_overflow="visible", transient=True,
            )
            self.vivo.start()
        else:
            self.vivo.update(renderizado, refresh=True)

    def _detener_vivo(self):
        if self.vivo is not None:
            self.vivo.stop()
            self.vivo = None

    def _imprimir(self, texto):
        if texto.strip():
            if self._publicado:
                self._consola.print()
            self._consola.print(self._renderizar(texto), highlight=False)
            self._publicado = True

    def cerrar(self):
        self._detener_vivo()
        self._imprimir(self.pendiente)
        self.pendiente = ""


def separar_bloques(texto):
    """Un bloque se confirma al comenzar una línea completa del bloque siguiente."""
    lineas = texto.splitlines(keepends=True)
    if not lineas:
        return "", texto
    tokens = MarkdownIt().enable("table").parse(texto)
    inicios = [
        token.map[0] for token in tokens
        if token.level == 0 and token.nesting >= 0 and token.map is not None
    ]
    cortes = [inicio for inicio in inicios[1:] if inicio < len(lineas)]
    if not cortes:
        return "", texto
    corte = sum(len(linea) for linea in lineas[:cortes[-1]])
    return texto[:corte], texto[corte:]
