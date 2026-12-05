"""Aplicación interactiva para conversar con la API local."""

import argparse
import difflib
import json
import os
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

import httpx
from prompt_toolkit import PromptSession
from prompt_toolkit.completion import Completer, Completion
from prompt_toolkit.history import FileHistory
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.output import ColorDepth
from prompt_toolkit.styles import Style as EstiloPrompt
from rich.console import Console
from rich.live import Live
from rich.markdown import Markdown
from rich.markup import escape
from rich.panel import Panel
from rich.prompt import Prompt
from rich.syntax import Syntax
from rich.table import Table
from rich.text import Text


from cli.cliente_api import (
    ClienteAPI, ErrorAutenticacion, ErrorCLI, EventoSSE, ResultadoFlujo,
    construir_solicitud, iterar_eventos_sse,
)
from cli.comandos import COMANDOS, COMANDOS_POR_ALIAS, Comando
from cli.entrada import (
    CompletadorCLI, HistorialSeguro, _enmarcar_sesion, _modo_simple, _preparar_salida,
    _recuadro_simulado, _ruta_historial, _teclas_decision, _teclas_entrada,
)
from cli.vista import SalidaMarkdown as _SalidaMarkdown
from cli.vista import mostrar_usuario, mostrar_encabezado, mostrar_pie
from cli.manejadores import ManejadoresCLI
from cli.seleccion import SeleccionCLI
from cli.sesiones import SesionesCLI
from cli import tema


URL_PREDETERMINADA = "http://127.0.0.1:8000"
class ConsolaCLI(Console):
    simple = False

    @property
    def options(self):
        opciones = super().options
        if self.simple or "NO_COLOR" in os.environ or not _es_terminal():
            opciones.encoding = "ascii"
        return opciones


console = ConsolaCLI(
    theme=tema.TEMA_RICH,
    no_color="NO_COLOR" in os.environ,
    force_interactive=False if "NO_COLOR" in os.environ else None,
)


def _es_terminal():
    return sys.stdin.isatty() and sys.stdout.isatty()


def _aviso(mensaje):
    _notificacion("aviso", "Aviso", mensaje, tema.AVISO)


def _error_ui(mensaje):
    _notificacion("error", "Error", mensaje, tema.ERROR)


def _notificacion(tipo, etiqueta, mensaje, estilo):
    simple = not _es_terminal() or "NO_COLOR" in os.environ or getattr(console, "simple", False)
    if tipo in ("error", "aviso"):
        console.print()
    console.print(Text(f"{tema.simbolo(tipo, simple)} {etiqueta}: {mensaje}", style=estilo))


def _informacion(mensaje):
    _notificacion("informacion", "Información", mensaje, tema.INFORMACION)


def _exito(mensaje):
    _notificacion("exito", "Listo", mensaje, tema.EXITO)


def _encabezado(nombre, estilo):
    mostrar_encabezado(console, nombre)


def _separar_entrada():
    console.print()


def _preguntar_conservar():
    pregunta = "¿Mantener la respuesta parcial o descartarla? [m/d] "
    try:
        if not _es_terminal():
            return Prompt.ask(pregunta, choices=["m", "d"], default="d").lower() == "m"
        sesion = PromptSession(
            key_bindings=_teclas_decision(),
            color_depth=(
                ColorDepth.DEPTH_1_BIT
                if "NO_COLOR" in os.environ or getattr(console, "simple", False) else None
            ),
        )
        return sesion.prompt(pregunta)
    except (EOFError, KeyboardInterrupt):
        return False


class SalidaMarkdown(_SalidaMarkdown):
    def __init__(self):
        super().__init__(console)


class ChatCLI(ManejadoresCLI, SesionesCLI, SeleccionCLI):
    """REPL para API: skills y herramientas permanecen bajo control del servidor."""

    def __init__(self, api, agente_solicitado=None, workspace_id=None, skills_solicitadas=None, simple=False):
        self.api = api
        self.agente_solicitado = agente_solicitado
        self.workspace_id = workspace_id
        self.skills_solicitadas = skills_solicitadas
        self.simple = _modo_simple(simple)
        self.agentes = []
        self.agente = None
        self.datos_agente = {}
        self.catalogo_skills = {}
        self.workspaces = []
        self._sesion_entrada = None
        self.skills_override = None
        self.modo = "agente"
        self.mensajes = []
        self.pendiente = False
        self.compactar = False
        self.ultima_duracion = None
        self.ultimo_uso = None
        self.sesion_id = None
        self.estado_sesion = None
        self.plan = []
        self.cantidad_mensajes_sesion = 0
        self.aprobacion_id = None

    @property
    def _consola(self):
        return console

    def _aviso(self, mensaje):
        _aviso(mensaje)

    def _error_ui(self, mensaje):
        _error_ui(mensaje)

    def _informacion(self, mensaje):
        _informacion(mensaje)

    def _exito(self, mensaje):
        _exito(mensaje)

    def _encabezado(self, nombre, estilo):
        _encabezado(nombre, estilo)

    def ejecutar(self):
        self.agentes = self._cargar_agentes()
        self.agente = self._elegir_agente(self.agente_solicitado)
        if self.agente is None:
            _informacion("Inicio cancelado.")
            return
        self._cargar_datos_agente()
        self._actualizar_skills()
        if self.skills_solicitadas is not None:
            self.skills_override = self._validar_skills(self.skills_solicitadas)
        else:
            self.skills_override = [
                skill["id"] for skill in self.catalogo_skills.values() if skill["habilitada"]
            ]
        if self.workspace_id is not None:
            self._validar_workspace(self.workspace_id)
        self._mostrar_inicio()

        while True:
            try:
                entrada = self._leer_entrada()
            except KeyboardInterrupt:
                _aviso("Entrada cancelada.")
                continue
            except EOFError:
                try:
                    if self._cmd_exit("") is False:
                        _informacion("Sesión cerrada.")
                        return
                except (EOFError, KeyboardInterrupt):
                    _informacion("Sesión cerrada.")
                    return
                continue
            texto = entrada.strip()
            if not texto:
                continue
            if texto.startswith("/"):
                try:
                    if not self._comando(texto):
                        return
                except KeyboardInterrupt:
                    _aviso("Comando cancelado.")
                continue
            self._enviar_mensaje(entrada)

    def _leer_entrada(self):
        if not _es_terminal():
            return Prompt.ask("\n> ")
        _separar_entrada()
        if self._sesion_entrada is None:
            self._sesion_entrada = PromptSession(
                history=HistorialSeguro(str(_ruta_historial())),
                completer=CompletadorCLI(self),
                complete_while_typing=False,
                key_bindings=_teclas_entrada(),
                multiline=True,
                style=(
                    None if self.simple or "NO_COLOR" in os.environ
                    else EstiloPrompt.from_dict(tema.PT_ESTILOS)
                ),
                placeholder=tema.PT_PLACEHOLDER,
                color_depth=(
                    ColorDepth.DEPTH_1_BIT if self.simple or "NO_COLOR" in os.environ else None
                ),
            )
            if not self.simple and "NO_COLOR" not in os.environ:
                _enmarcar_sesion(self._sesion_entrada, lambda: self.agente)
        if self.simple and "NO_COLOR" not in os.environ:
            console.print(_recuadro_simulado(simple=True, ancho=console.width))
        return self._sesion_entrada.prompt("> ", bottom_toolbar=self._barra_estado)

    def _barra_estado(self):
        skills = ", ".join(self._skills_activas()) or "ninguna"
        total = self.ultimo_uso.get("total_tokens") if self.ultimo_uso else None
        tokens = str(total) if type(total) is int else "-"
        valores = [self.agente or "ninguno", self.modo, skills, self.workspace_id or "ninguno",
                   self.sesion_id or "ninguna", tokens]
        etiquetas = ["Agente", "Modo", "Skills", "Workspace", "Sesión", "Tokens"]
        separador = tema.SEPARACION_SIMPLE if self.simple or "NO_COLOR" in os.environ else tema.SEPARACION
        segmentos = [f"{clave}: {valor}" for clave, valor in zip(etiquetas, valores)]
        texto = separador.join(segmentos)
        if _es_terminal() and len(texto) > console.width:
            texto = separador.join(valores)
        return texto

    def _mostrar_inicio(self):
        console.print(Text("servidor-agente-local", style=tema.ACENTO))
        console.print(Text(self.api.base_url, style=tema.ATENUADO))
        console.print(Text("/ayuda · /modo · /agente · /habilidades · /salir", style=tema.ATENUADO))
        if self.workspace_id and not self._requiere_workspace():
            _aviso("El workspace no da acceso a archivos por sí solo. Activa la skill archivos con /habilidades.")

    def _enviar_mensaje(self, texto):
        if self.sesion_id is not None:
            if self.estado_sesion == "aprobacion":
                _aviso("Hay un cambio pendiente. Usa /aprobar o /rechazar.")
                return
            mostrar_usuario(console, texto)
            self._enviar_turno_sesion(texto)
            return
        if self.pendiente:
            _aviso("Hay un turno pendiente. Usa /retry, /discard o /new.")
            return
        if self._requiere_workspace() and not self.workspace_id:
            _aviso("Sin workspace no hay acceso a archivos. Usa /workspace cuando lo necesites.")
        mostrar_usuario(console, texto)
        self.mensajes.append({"role": "user", "content": texto})
        self.pendiente = True
        self._enviar_turno()

    def _pegar_mensaje(self):
        if self.pendiente:
            _aviso("Hay un turno pendiente. Usa /retry, /discard o /new.")
            return
        console.print("Escribe o pega el mensaje; /fin en una línea lo envía y /cancelar lo descarta.")
        lineas = []
        try:
            while True:
                linea = console.input()
                if linea in ("/cancel", "/cancelar"):
                    _aviso("Mensaje descartado.")
                    return
                if linea in ("/end", "/fin"):
                    break
                lineas.append(linea)
        except (EOFError, KeyboardInterrupt):
            _aviso("Mensaje descartado.")
            return
        texto = "\n".join(lineas)
        if not texto.strip():
            _aviso("El mensaje está vacío.")
            return
        self._enviar_mensaje(texto)


    @staticmethod
    def _elegir_id(elementos, nombre):
        while True:
            eleccion = Prompt.ask(
                f"{nombre} (número o ID; Enter o /cancelar para cancelar)", default="",
                show_default=False,
            ).strip()
            if not eleccion or eleccion in ("/cancel", "/cancelar"):
                return None
            if eleccion.isdigit() and 1 <= int(eleccion) <= len(elementos):
                return elementos[int(eleccion) - 1]["id"]
            if any(item["id"] == eleccion for item in elementos):
                return eleccion
            _aviso("Selecciona un número o ID de la lista, o cancela con Enter.")


    def _enviar_turno(self):
        cuerpo = construir_solicitud(
            self.agente,
            self.mensajes,
            skills=self.skills_override,
            workspace_id=self.workspace_id,
            compactar=self.compactar,
            modo=self.modo,
        )
        salida = SalidaMarkdown()
        _encabezado(self.agente or "Asistente", tema.ASISTENTE)
        inicio = time.monotonic()
        self.ultimo_uso = None
        espera = console.status("Esperando respuesta de la API...", spinner="dots")
        espera.start()
        interrumpido = False
        try:
            resultado = self.api.completar_stream(cuerpo, salida.agregar)
        except KeyboardInterrupt:
            interrumpido = True
        except ErrorCLI as error:
            _error_ui(str(error))
            _aviso("El mensaje sigue pendiente; revisa el estado antes de usar /retry.")
            return
        finally:
            espera.stop()
            salida.cerrar()
            self.ultima_duracion = time.monotonic() - inicio

        if interrumpido:
            self._resolver_interrupcion(salida.texto)
            return
        self.ultimo_uso = resultado.uso
        if resultado.motivo_fin == "length":
            _aviso("Respuesta incompleta: se alcanzó el límite de tokens.")
            _aviso("El mensaje sigue pendiente; /retry puede volver a ejecutar skills.")
            return
        if not resultado.texto.strip():
            _aviso("La API no devolvió texto final; el mensaje sigue pendiente.")
            return
        if resultado.mensajes_compactados is not None:
            self.mensajes = resultado.mensajes_compactados
        self.mensajes.append({"role": "assistant", "content": resultado.texto})
        self.pendiente = False
        tokens = resultado.uso.get("total_tokens") if resultado.uso else None
        mostrar_pie(console, self.ultima_duracion, tokens)

    def _resolver_interrupcion(self, texto):
        _aviso("Respuesta interrumpida; comprueba los posibles efectos de skills.")
        if not texto.strip():
            _aviso("No se recibió texto; el turno sigue pendiente para /retry o /discard.")
        elif _preguntar_conservar():
            self.mensajes.append({"role": "assistant", "content": texto})
            self.pendiente = False
            _aviso("Respuesta parcial conservada en el historial.")
        else:
            _aviso("Respuesta parcial descartada; el turno sigue pendiente para /retry o /discard.")


    @staticmethod
    def _confirmar(pregunta):
        simple = not _es_terminal() or "NO_COLOR" in os.environ or getattr(console, "simple", False)
        return Prompt.ask(
            f"[{tema.INFORMACION}]{tema.simbolo('informacion', simple)} Confirmación:"
            f"[/{tema.INFORMACION}] {escape(pregunta)}",
            choices=["s", "n"], default="n",
        ).lower() == "s"

    @staticmethod
    def _ayuda():
        console.print(Text("Comandos", style=tema.TITULO))
        for comando in COMANDOS:
            nombres = ", ".join((comando.nombre, *comando.alias))
            console.print(Text(f"{nombres} {comando.argumentos}  {comando.descripcion}"))
        console.print(
            "Enter cancela los menús. /fin envía y /cancelar descarta en /pegar.\n"
            "Las skills se ejecutan en el servidor; el CLI no ejecuta comandos locales."
        )


def main(argv=None):
    parser = argparse.ArgumentParser(description="Chat interactivo para servidor-agente-local.")
    parser.add_argument(
        "--server", help="URL base de la API; omite la selección interactiva.",
    )
    parser.add_argument("--agent", help="ID de agente; si se omite, se elige al iniciar.")
    parser.add_argument("--workspace", help="ID de workspace permitido.")
    parser.add_argument("--simple", action="store_true", help="Usa bordes ASCII y entrada sin recuadro dinámico.")
    parser.add_argument(
        "--skill", action="append", dest="skills",
        help="Skill habilitada para esta sesión; puede repetirse.",
    )
    args = parser.parse_args(argv)
    _preparar_salida()
    if isinstance(console, ConsolaCLI):
        console.simple = _modo_simple(args.simple)
        console.no_color = console.simple or "NO_COLOR" in os.environ
    try:
        servidor_default = os.environ.get("SERVIDOR_URL") or URL_PREDETERMINADA
        servidor = args.server
        while True:
            if servidor is None:
                servidor = Prompt.ask("URL del servidor", default=servidor_default).strip()
            clave = os.environ.get("API_KEY") if (
                args.server is not None or servidor.rstrip("/") == servidor_default.rstrip("/")
            ) else None
            while True:
                try:
                    with ClienteAPI(servidor, clave) as api:
                        ChatCLI(api, args.agent, args.workspace, args.skills, simple=args.simple).ejecutar()
                    return 0
                except ErrorAutenticacion as error:
                    _error_ui(str(error))
                    _informacion("Introduce la API key para este servidor; no se guardará.")
                    clave = Prompt.ask(
                        "API key (Enter cancela)", password=True, default="", show_default=False,
                    )
                    if not clave:
                        return 1
                except (ErrorCLI, httpx.HTTPError) as error:
                    _error_ui(str(error))
                    if args.server is not None:
                        return 1
                    _informacion("Elige otro servidor o usa Ctrl+C para salir.")
                    servidor = None
                    break
    except (EOFError, KeyboardInterrupt):
        _informacion("CLI cancelado.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
