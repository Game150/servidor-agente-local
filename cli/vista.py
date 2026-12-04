"""Renderizado de respuestas Markdown."""

from rich.live import Live
from rich.markdown import Markdown
from cli import tema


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
