"""Historial, completado y teclas de entrada."""

import codecs
import os
import sys
from pathlib import Path

from prompt_toolkit.completion import Completer, Completion
from prompt_toolkit.history import FileHistory
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.layout import Dimension, HSplit, VSplit, Window
from prompt_toolkit.layout.controls import FormattedTextControl
from prompt_toolkit.utils import get_cwidth
from rich.panel import Panel
from rich.text import Text

from cli.comandos import COMANDOS_POR_ALIAS
from cli import tema


def _salida_utf8():
    try:
        return codecs.lookup(sys.stdout.encoding or "").name == "utf-8"
    except LookupError:
        return False


def _modo_simple(solicitado=False):
    variable = os.environ.get("CLI_SIMPLE", "").strip().lower()
    return solicitado or variable in ("1", "true", "yes", "on", "si", "sí") or not _salida_utf8()


def _preparar_salida():
    if not _salida_utf8() and hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="backslashreplace")


def _recuadro_simulado(simple=False, ancho=100, demo=False):
    return Panel(
        Text("Escribe tu mensaje aquí..." if demo else "Escribe tu mensaje debajo."),
        title="Entrada simulada" if demo else "Entrada", box=tema.borde(simple),
        width=min(ancho, 100),
    )


def _altura_entrada(texto, filas_terminal, columnas_terminal):
    ancho = max(1, min(columnas_terminal, 100) - 4)
    lineas = sum(max(1, (get_cwidth(linea.expandtabs(4)) + ancho - 1) // ancho)
                 for linea in texto.split("\n"))
    limite = max(1, min(10, filas_terminal // 3))
    return min(lineas, limite)


def _ayuda_entrada(columnas_terminal):
    ancho = max(0, min(columnas_terminal, 100) - 2)
    return next((texto for texto in tema.AYUDA_ENTRADA if get_cwidth(texto) <= ancho), "")


def _enmarcar_sesion(sesion, nombre=None):
    """Conserva el control y los menús de PromptSession dentro del marco."""
    sesion.reserve_space_for_menu = 0
    layout = sesion.app.layout.container
    entrada = layout.children[0].alternative_content

    def borde(izquierda, derecha, texto=None):
        etiqueta = [] if texto is None else [
            Window(
                FormattedTextControl(lambda: [(tema.PT_AYUDA, texto())]),
                width=lambda: Dimension(preferred=len(texto()), max=len(texto())),
            ),
        ]
        return VSplit([
            Window(char=izquierda, width=1), *etiqueta, Window(char=tema.MARCO[4]),
            Window(char=derecha, width=1),
        ], height=1)

    superior_i, superior_d, inferior_i, inferior_d, _, vertical = tema.MARCO
    titulo = (lambda: f" {str(nombre() or 'Asistente')[:30]} ") if nombre else None
    ayuda = (lambda: _ayuda_entrada(sesion.app.output.get_size().columns)) if nombre else None
    def altura():
        tamano = sesion.app.output.get_size()
        return _altura_entrada(sesion.default_buffer.text, tamano.rows, tamano.columns)

    marco = HSplit([
        borde(superior_i, superior_d, titulo),
        VSplit([Window(char=vertical, width=1), entrada, Window(char=vertical, width=1)],
               height=lambda: Dimension.exact(altura())),
        borde(inferior_i, inferior_d, ayuda),
    ], width=Dimension(preferred=100, max=100))
    layout.children[0] = VSplit(
        [marco, Window(width=Dimension(preferred=0))],
        height=lambda: Dimension.exact(altura() + 2),
    )


def _ruta_historial():
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    else:
        base = Path.home() / ".local" / "share"
    return base / "servidor-agente-local" / "historial"


class HistorialSeguro(FileHistory):
    """Conserva el historial cuando el directorio del usuario está disponible."""

    def load_history_strings(self):
        try:
            yield from super().load_history_strings()
        except (OSError, UnicodeError):
            return

    def store_string(self, string):
        try:
            Path(self.filename).parent.mkdir(parents=True, exist_ok=True)
            super().store_string(string)
        except (OSError, UnicodeError):
            return


class CompletadorCLI(Completer):
    def __init__(self, cli):
        self.cli = cli

    def get_completions(self, document, complete_event):
        texto = document.text_before_cursor
        if not texto.startswith("/") or "\n" in texto:
            return
        nombre, separador, argumento = texto.partition(" ")
        if not separador:
            candidatos = COMANDOS_POR_ALIAS
            prefijo = nombre
        else:
            comando = COMANDOS_POR_ALIAS.get(nombre)
            if comando is None:
                return
            candidatos = self._argumentos(comando.nombre)
            prefijo = argumento.lstrip()
        for candidato in candidatos:
            if candidato.lower().startswith(prefijo.lower()):
                yield Completion(candidato, start_position=-len(prefijo))

    def _argumentos(self, comando):
        if comando == "/agent":
            return [item["id"] for item in self.cli.agentes]
        if comando == "/mode":
            return ["agente", "planificacion"]
        if comando == "/skills":
            return [*self.cli.catalogo_skills, "off", "reset"]
        if comando == "/workspace":
            return [item["id"] for item in self.cli.workspaces]
        if comando == "/session":
            return ["crear", "create", "listar", "list", "abrir", "open", "eliminar", "delete"]
        if comando == "/compact":
            return ["activar", "desactivar", "on", "off"]
        return []


def _teclas_entrada():
    teclas = KeyBindings()

    @teclas.add("enter")
    def enviar(evento):
        evento.current_buffer.validate_and_handle()

    @teclas.add("escape", "enter", eager=True)
    def nueva_linea(evento):
        evento.current_buffer.insert_text("\n")

    return teclas


def _teclas_decision():
    teclas = KeyBindings()
    for tecla in ("m", "M"):
        teclas.add(tecla, eager=True)(lambda evento: evento.app.exit(result=True))
    for tecla in ("d", "D"):
        teclas.add(tecla, eager=True)(lambda evento: evento.app.exit(result=False))
    return teclas
