"""Renderizado de respuestas Markdown."""

from rich.live import Live
from rich.markdown import Markdown
from rich.panel import Panel
from rich.rule import Rule
from rich.text import Text
from cli import tema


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
    """Actualiza Markdown mientras llegan fragmentos del asistente."""

    def __init__(self, consola):
        self._consola = consola
        self.texto = ""
        self.vivo = None

    def agregar(self, fragmento):
        self.texto += fragmento
        if not self._consola.is_terminal:
            return
        renderizado = Markdown(self.texto, code_theme=tema.CODIGO)
        if self.vivo is None:
            self.vivo = Live(
                renderizado, console=self._consola, refresh_per_second=8,
                vertical_overflow="visible",
            )
            self.vivo.start()
        else:
            self.vivo.update(renderizado, refresh=True)

    def cerrar(self):
        if self.vivo is not None:
            self.vivo.stop()
            self.vivo = None
        elif self.texto:
            self._consola.print(Markdown(self.texto, code_theme=tema.CODIGO))
