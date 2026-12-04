"""Historial, completado y teclas de entrada."""

import os
import sys
from pathlib import Path

from prompt_toolkit.completion import Completer, Completion
from prompt_toolkit.history import FileHistory
from prompt_toolkit.key_binding import KeyBindings

from cli.comandos import COMANDOS_POR_ALIAS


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
