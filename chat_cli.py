"""CLI interactivo para conversar con la API local."""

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
from rich.console import Console
from rich.live import Live
from rich.markdown import Markdown
from rich.markup import escape
from rich.panel import Panel
from rich.prompt import Prompt
from rich.syntax import Syntax
from rich.table import Table
from rich.text import Text


URL_PREDETERMINADA = "http://127.0.0.1:8000"
console = Console(no_color="NO_COLOR" in os.environ)


@dataclass(frozen=True)
class Comando:
    nombre: str
    alias: tuple[str, ...]
    descripcion: str
    argumentos: str
    manejador: str


COMANDOS = (
    Comando("/help", ("/ayuda",), "Muestra esta ayuda.", "", "_cmd_help"),
    Comando("/exit", ("/salir", "/quit"), "Cierra el CLI con confirmación.", "", "_cmd_exit"),
    Comando("/new", ("/nuevo", "/clear"), "Inicia otra conversación.", "", "_cmd_new"),
    Comando("/discard", ("/descartar",), "Descarta el turno pendiente.", "", "_cmd_discard"),
    Comando("/retry", ("/reintentar",), "Reintenta el turno pendiente.", "", "_cmd_retry"),
    Comando("/agent", ("/agente",), "Elige un agente.", "[ID]", "_cmd_agent"),
    Comando("/paste", ("/pegar",), "Escribe un mensaje multilínea.", "", "_cmd_paste"),
    Comando("/skills", ("/habilidades",), "Alterna skills o usa off/reset.", "[ID|off|reset]", "_cmd_skills"),
    Comando("/workspace", ("/espacio",), "Elige un workspace.", "[ID]", "_cmd_workspace"),
    Comando("/compact", ("/compactar",), "Configura la compactación.", "activar|desactivar", "_cmd_compact"),
    Comando("/status", ("/estado",), "Muestra el estado del chat.", "", "_cmd_status"),
    Comando("/session", ("/sesion",), "Gestiona sesiones guardadas.", "crear|listar|abrir ID|eliminar ID", "_cmd_session"),
    Comando("/plan", (), "Muestra el plan de la sesión.", "", "_cmd_plan"),
    Comando("/aprobar", ("/approve",), "Aprueba el cambio mostrado.", "", "_cmd_aprobar"),
    Comando("/rechazar", ("/reject",), "Rechaza el cambio mostrado.", "", "_cmd_rechazar"),
)
COMANDOS_POR_ALIAS = {
    nombre: comando for comando in COMANDOS for nombre in (comando.nombre, *comando.alias)
}


def _es_terminal():
    return sys.stdin.isatty() and sys.stdout.isatty()


def _aviso(mensaje):
    console.print(Text(f"Aviso: {mensaje}", style="yellow"))


def _error_ui(mensaje):
    console.print(Text(f"Error: {mensaje}", style="bold red"))


def _encabezado(nombre, estilo):
    console.print(Text(f"\n{nombre}", style=estilo))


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


def _preguntar_conservar():
    pregunta = "¿Mantener la respuesta parcial o descartarla? [m/d] "
    try:
        if not _es_terminal():
            return Prompt.ask(pregunta, choices=["m", "d"], default="d").lower() == "m"
        sesion = PromptSession(
            key_bindings=_teclas_decision(),
            color_depth=ColorDepth.DEPTH_1_BIT if "NO_COLOR" in os.environ else None,
        )
        return sesion.prompt(pregunta)
    except (EOFError, KeyboardInterrupt):
        return False


class ErrorCLI(Exception):
    """Error legible del cliente CLI o de su contrato con la API."""


class ErrorAutenticacion(ErrorCLI):
    """La API rechazó o requiere una clave."""


@dataclass(frozen=True)
class EventoSSE:
    nombre: str
    datos: str


@dataclass(frozen=True)
class ResultadoFlujo:
    texto: str
    mensajes_compactados: list[dict] | None
    uso: dict | None
    motivo_fin: str | None


def iterar_eventos_sse(lineas):
    """Agrupa líneas SSE en eventos, respetando varios campos data."""
    nombre = "message"
    datos = []
    for linea in lineas:
        if not linea:
            if datos:
                yield EventoSSE(nombre, "\n".join(datos))
            nombre = "message"
            datos = []
            continue
        if linea.startswith(":"):
            continue
        campo, separador, valor = linea.partition(":")
        if separador and valor.startswith(" "):
            valor = valor[1:]
        if campo == "event":
            nombre = valor or "message"
        elif campo == "data":
            datos.append(valor)
    if datos:
        yield EventoSSE(nombre, "\n".join(datos))


def construir_solicitud(agente, mensajes, skills=None, workspace_id=None, compactar=False):
    """Construye la solicitud compatible con el contrato de chat de la API."""
    cuerpo = {
        "model": agente,
        "messages": [dict(mensaje) for mensaje in mensajes],
        "stream": True,
        "stream_options": {"include_usage": True},
    }
    if skills is not None:
        cuerpo["skills"] = list(skills)
    if workspace_id is not None:
        cuerpo["workspace_id"] = workspace_id
    if compactar:
        cuerpo["compactar_contexto"] = True
    return cuerpo


class ClienteAPI:
    """Cliente HTTP de solo chat; nunca inicia ni detiene el motor."""

    def __init__(self, base_url, api_key=None, transport=None):
        try:
            url = httpx.URL(base_url)
        except (TypeError, ValueError) as error:
            raise ErrorCLI("La URL del servidor no es válida.") from error
        if (
            url.scheme not in ("http", "https") or not url.host or url.query or url.fragment
            or url.username or url.password
        ):
            raise ErrorCLI("La URL debe ser HTTP(S), sin credenciales, query ni fragmento.")
        self.base_url = str(url).rstrip("/")
        cabeceras = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self._http = httpx.Client(
            headers=cabeceras,
            timeout=httpx.Timeout(None, connect=5.0),
            transport=transport,
        )

    def __enter__(self):
        return self

    def __exit__(self, tipo, valor, traza):
        self.close()

    def close(self):
        self._http.close()

    def obtener_json(self, ruta):
        return self._solicitar_json("GET", ruta)

    def enviar_json(self, ruta, cuerpo):
        return self._solicitar_json("POST", ruta, cuerpo)

    def eliminar_json(self, ruta):
        return self._solicitar_json("DELETE", ruta)

    def _solicitar_json(self, metodo, ruta, cuerpo=None):
        try:
            respuesta = self._http.request(
                metodo, self.base_url + ruta, json=cuerpo,
                timeout=None if metodo == "POST" and ruta.endswith(("/turn", "/approval")) else 5.0,
            )
            respuesta.raise_for_status()
            datos = respuesta.json()
        except httpx.HTTPStatusError as error:
            if error.response.status_code == 401:
                raise ErrorAutenticacion(self._detalle_error(error.response)) from error
            raise ErrorCLI(self._detalle_error(error.response)) from error
        except httpx.RequestError as error:
            raise ErrorCLI(f"No se pudo conectar con {self.base_url}: {error}") from error
        except ValueError as error:
            raise ErrorCLI("La API devolvió una respuesta JSON inválida.") from error
        if not isinstance(datos, dict):
            raise ErrorCLI("La API devolvió una respuesta JSON inválida.")
        return datos

    def completar_stream(self, cuerpo, al_recibir_texto):
        """Consume SSE de chat y devuelve solo el estado final validado."""
        try:
            with self._http.stream(
                "POST", self.base_url + "/v1/chat/completions", json=cuerpo,
            ) as respuesta:
                if respuesta.status_code >= 400:
                    respuesta.read()
                    raise ErrorCLI(self._detalle_error(respuesta))
                if "text/event-stream" not in respuesta.headers.get("content-type", "").lower():
                    raise ErrorCLI("La API no devolvió un flujo SSE.")

                texto = []
                mensajes_compactados = None
                uso = None
                motivo_fin = None
                terminado = False
                for evento in iterar_eventos_sse(respuesta.iter_lines()):
                    if evento.datos == "[DONE]":
                        terminado = True
                        break
                    try:
                        datos = json.loads(evento.datos)
                    except json.JSONDecodeError as error:
                        raise ErrorCLI("La API envió un evento SSE inválido.") from error
                    if not isinstance(datos, dict):
                        raise ErrorCLI("La API envió un evento SSE inválido.")
                    if "error" in datos:
                        detalle = datos["error"]
                        if isinstance(detalle, dict):
                            detalle = detalle.get("message", "Error de la API.")
                        raise ErrorCLI(f"Error de la API: {detalle}")
                    if evento.nombre == "contexto_compactado":
                        historial = datos.get("messages")
                        if not isinstance(historial, list) or not all(
                            isinstance(mensaje, dict) for mensaje in historial
                        ):
                            raise ErrorCLI("La API devolvió un historial compactado inválido.")
                        mensajes_compactados = historial
                        continue
                    if isinstance(datos.get("usage"), dict):
                        uso = datos["usage"]
                    elecciones = datos.get("choices")
                    if elecciones == [] or (
                        elecciones is None and isinstance(datos.get("usage"), dict)
                    ):
                        continue
                    if not isinstance(elecciones, list) or not elecciones or not isinstance(
                        elecciones[0], dict,
                    ):
                        raise ErrorCLI("La API envió un evento SSE sin choices válidas.")
                    eleccion = elecciones[0]
                    delta = eleccion.get("delta")
                    if not isinstance(delta, dict):
                        raise ErrorCLI("La API envió un delta SSE inválido.")
                    if delta.get("tool_calls"):
                        raise ErrorCLI(
                            "La API devolvió llamadas de herramientas externas; el CLI no las ejecuta."
                        )
                    fragmento = delta.get("content")
                    if fragmento is not None:
                        if not isinstance(fragmento, str):
                            raise ErrorCLI("La API envió contenido SSE inválido.")
                        texto.append(fragmento)
                        al_recibir_texto(fragmento)
                    motivo = eleccion.get("finish_reason")
                    if motivo is not None:
                        if not isinstance(motivo, str):
                            raise ErrorCLI("La API envió un motivo de finalización inválido.")
                        motivo_fin = motivo
                if not terminado:
                    raise ErrorCLI("La API cerró el flujo SSE antes de [DONE].")
                return ResultadoFlujo(
                    "".join(texto), mensajes_compactados, uso, motivo_fin,
                )
        except httpx.HTTPError as error:
            raise ErrorCLI(f"Error de conexión durante el chat: {error}") from error

    @staticmethod
    def _detalle_error(respuesta):
        try:
            datos = respuesta.json()
        except ValueError:
            return f"Error HTTP {respuesta.status_code}: {respuesta.text[:300]}"
        error = datos.get("error") if isinstance(datos, dict) else None
        if isinstance(error, dict) and isinstance(error.get("message"), str):
            detalle = error["message"]
        elif isinstance(error, str):
            detalle = error
        else:
            detalle = f"Error HTTP {respuesta.status_code}."
        return f"Error HTTP {respuesta.status_code}: {detalle}"


class SalidaMarkdown:
    """Actualiza Markdown mientras llegan fragmentos del asistente."""

    def __init__(self):
        self.texto = ""
        self.vivo = None

    def agregar(self, fragmento):
        self.texto += fragmento
        if not console.is_terminal:
            return
        renderizado = Markdown(self.texto, code_theme="monokai")
        if self.vivo is None:
            self.vivo = Live(
                renderizado, console=console, refresh_per_second=8,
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
            console.print(Markdown(self.texto, code_theme="monokai"))


class ChatCLI:
    """REPL para API: skills y herramientas permanecen bajo control del servidor."""

    def __init__(self, api, agente_solicitado=None, workspace_id=None, skills_solicitadas=None):
        self.api = api
        self.agente_solicitado = agente_solicitado
        self.workspace_id = workspace_id
        self.skills_solicitadas = skills_solicitadas
        self.agentes = []
        self.agente = None
        self.datos_agente = {}
        self.catalogo_skills = {}
        self.workspaces = []
        self._sesion_entrada = None
        self.skills_override = None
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

    def ejecutar(self):
        self.agentes = self._cargar_agentes()
        self.agente = self._elegir_agente(self.agente_solicitado)
        if self.agente is None:
            console.print("Inicio cancelado.")
            return
        self._cargar_datos_agente()
        self._actualizar_skills()
        if self.skills_solicitadas is not None:
            self.skills_override = self._validar_skills(self.skills_solicitadas)
        if self.workspace_id is not None:
            self._validar_workspace(self.workspace_id)
        console.print(Panel.fit(
            f"[bold magenta]servidor-agente-local[/bold magenta]\n"
            f"[dim]{escape(self.api.base_url)}[/dim]",
            border_style="magenta",
        ))
        self._mostrar_seleccion()
        console.print(
            "[dim]Usa /paste para mensajes multilínea y /help para ver los comandos. "
            "El primer mensaje puede cargar el motor.[/dim]"
        )

        while True:
            try:
                entrada = self._leer_entrada()
            except KeyboardInterrupt:
                _aviso("Entrada cancelada.")
                continue
            except EOFError:
                try:
                    if self._cmd_exit("") is False:
                        console.print("\nSesión cerrada.")
                        return
                except (EOFError, KeyboardInterrupt):
                    console.print("\nSesión cerrada.")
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
            return Prompt.ask("\n[bold green]>[/bold green]")
        if self._sesion_entrada is None:
            self._sesion_entrada = PromptSession(
                history=HistorialSeguro(str(_ruta_historial())),
                completer=CompletadorCLI(self),
                complete_while_typing=False,
                key_bindings=_teclas_entrada(),
                multiline=True,
                color_depth=ColorDepth.DEPTH_1_BIT if "NO_COLOR" in os.environ else None,
            )
        return self._sesion_entrada.prompt("> ", bottom_toolbar=self._barra_estado)

    def _barra_estado(self):
        skills = ", ".join(self._skills_activas()) or "ninguna"
        total = self.ultimo_uso.get("total_tokens") if self.ultimo_uso else None
        tokens = str(total) if type(total) is int else "—"
        return (
            f" Agente: {self.agente or 'ninguno'} | Skills: {skills}"
            f" | Workspace: {self.workspace_id or 'ninguno'}"
            f" | Sesión: {self.sesion_id or 'ninguna'} | Tokens: {tokens} "
        )

    def _enviar_mensaje(self, texto):
        if self.sesion_id is not None:
            if self.estado_sesion == "aprobacion":
                _aviso("Hay un cambio pendiente. Usa /aprobar o /rechazar.")
                return
            _encabezado("Tú", "bold green")
            console.print(Text(texto))
            self._enviar_turno_sesion(texto)
            return
        if self.pendiente:
            _aviso("Hay un turno pendiente. Usa /retry, /discard o /new.")
            return
        if self._requiere_workspace() and not self.workspace_id:
            _aviso("La skill de archivos requiere un workspace. Usa /workspace.")
            return
        _encabezado("Tú", "bold green")
        console.print(Text(texto))
        self.mensajes.append({"role": "user", "content": texto})
        self.pendiente = True
        self._enviar_turno()

    def _pegar_mensaje(self):
        if self.pendiente:
            _aviso("Hay un turno pendiente. Usa /retry, /discard o /new.")
            return
        if self._requiere_workspace() and not self.workspace_id:
            _aviso("La skill de archivos requiere un workspace. Usa /workspace.")
            return
        console.print("Escribe o pega el mensaje; /fin en una línea lo envía y /cancelar lo descarta.")
        lineas = []
        try:
            while True:
                linea = console.input()
                if linea in ("/cancel", "/cancelar"):
                    console.print("Mensaje descartado.")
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

    def _cargar_agentes(self):
        datos = self.api.obtener_json("/v1/models")
        agentes = datos.get("data")
        if not isinstance(agentes, list) or not all(
            isinstance(agente, dict) and isinstance(agente.get("id"), str)
            for agente in agentes
        ):
            raise ErrorCLI("La API devolvió un catálogo de agentes inválido.")
        if not agentes:
            raise ErrorCLI("No hay agentes configurados en la API.")
        return agentes

    def _elegir_agente(self, solicitado=None):
        if solicitado is not None:
            if not any(item["id"] == solicitado for item in self.agentes):
                raise ErrorCLI(f"No existe el agente '{solicitado}'.")
            return solicitado
        tabla = Table(title="Agentes", show_header=True, header_style="bold cyan")
        tabla.add_column("#", style="green")
        tabla.add_column("ID")
        for indice, item in enumerate(self.agentes, 1):
            tabla.add_row(str(indice), Text(item["id"]))
        console.print(tabla)
        return self._elegir_id(self.agentes, "Agente")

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

    def _cargar_datos_agente(self, agente=None):
        identificador = agente if agente is not None else self.agente
        datos = self.api.obtener_json("/agents/" + quote(identificador, safe=""))
        skills = datos.get("skills", [])
        if datos.get("id") != identificador or not isinstance(skills, list) or not all(
            isinstance(skill, str) for skill in skills
        ):
            raise ErrorCLI("La API devolvió una configuración de agente inválida.")
        self.datos_agente = datos
        self.skills_override = None

    def _actualizar_skills(self):
        datos = self.api.obtener_json("/agent/skills")
        skills = datos.get("skills")
        if not isinstance(skills, list) or not all(
            isinstance(skill, dict)
            and isinstance(skill.get("id"), str)
            and isinstance(skill.get("nombre"), str)
            and isinstance(skill.get("habilitada"), bool)
            and isinstance(skill.get("herramientas"), list)
            and all(isinstance(nombre, str) for nombre in skill["herramientas"])
            for skill in skills
        ):
            raise ErrorCLI("La API devolvió un catálogo de skills inválido.")
        self.catalogo_skills = {skill["id"]: skill for skill in skills}

    def _validar_skills(self, ids):
        if len(ids) > 2 or len(set(ids)) != len(ids):
            raise ErrorCLI("Puedes activar como máximo dos skills distintas.")
        for identificador in ids:
            skill = self.catalogo_skills.get(identificador)
            if skill is None:
                raise ErrorCLI(f"No existe la skill '{identificador}'.")
            if not skill["habilitada"]:
                raise ErrorCLI(f"La skill '{identificador}' está deshabilitada en el servidor.")
        return list(ids)

    def _skills_activas(self):
        return self.datos_agente.get("skills", []) if self.skills_override is None else self.skills_override

    def _requiere_workspace(self):
        return any(
            nombre.startswith("archivos_")
            for identificador in self._skills_activas()
            for nombre in self.catalogo_skills.get(identificador, {}).get("herramientas", [])
        )

    def _validar_workspace(self, identificador):
        datos = self.api.obtener_json("/agent/workspaces")
        workspaces = datos.get("workspaces")
        if not isinstance(workspaces, list) or not all(
            isinstance(item, dict) and isinstance(item.get("id"), str)
            for item in workspaces
        ):
            raise ErrorCLI("La API devolvió un catálogo de workspaces inválido.")
        self.workspaces = workspaces
        if not any(item["id"] == identificador for item in workspaces):
            raise ErrorCLI(f"No existe el workspace '{identificador}'.")

    def _mostrar_seleccion(self):
        console.print(
            f"[bold cyan]Agente:[/bold cyan] {escape(self.agente)}"
            f"  [bold cyan]Workspace:[/bold cyan] {escape(self.workspace_id or 'ninguno')}"
        )
        activas = ", ".join(self._skills_activas()) or "ninguna"
        console.print(f"[bold cyan]Skills:[/bold cyan] {escape(activas)}")
        if self.workspace_id and not self._requiere_workspace():
            _aviso(
                "El workspace no da acceso a archivos por sí solo. "
                "Activa la skill archivos con /habilidades."
            )

    def _enviar_turno(self):
        cuerpo = construir_solicitud(
            self.agente,
            self.mensajes,
            skills=self.skills_override,
            workspace_id=self.workspace_id,
            compactar=self.compactar,
        )
        salida = SalidaMarkdown()
        _encabezado(self.agente or "Asistente", "bold cyan")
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
        resumen = f"{self.ultima_duracion:.1f} s"
        if type(tokens) is int:
            resumen += f"  ·  {tokens} tokens"
        else:
            resumen += "  ·  tokens no disponibles"
        console.print(f"[dim]{resumen}[/dim]")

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

    def _enviar_turno_sesion(self, texto):
        espera = console.status("Procesando sesión...", spinner="dots")
        espera.start()
        try:
            datos = self.api.enviar_json(
                "/agent/sessions/" + quote(self.sesion_id, safe="") + "/turn",
                {"mensaje": texto},
            )
        except KeyboardInterrupt:
            _aviso("Solicitud interrumpida; el servidor podría seguir ejecutándola.")
            _aviso("Consulta /sesion abrir ID para revisar el estado antes de continuar.")
            return
        except ErrorCLI as error:
            _error_ui(str(error))
            _aviso("Consulta /sesion abrir ID para revisar el estado antes de continuar.")
            return
        finally:
            espera.stop()
        try:
            self._mostrar_sesion(datos)
        except ErrorCLI as error:
            _error_ui(str(error))
            _aviso("Consulta /sesion abrir ID para revisar el estado antes de continuar.")

    def _mostrar_sesion(self, datos):
        estado = datos.get("estado")
        plan = datos.get("plan")
        mensajes = datos.get("mensajes")
        pregunta = datos.get("pregunta")
        aprobacion = datos.get("aprobacion")
        if (
            estado not in ("lista", "esperando", "aprobacion", "ejecutando", "interrumpida")
            or not isinstance(plan, list) or not isinstance(mensajes, list)
            or any(not isinstance(paso, dict) or not isinstance(paso.get("descripcion"), str)
                   or paso.get("estado") not in ("pendiente", "en_curso", "completado") for paso in plan)
            or (estado == "esperando" and (
                not isinstance(pregunta, dict) or not isinstance(pregunta.get("texto"), str)
            ))
            or (estado == "aprobacion" and (
                not isinstance(aprobacion, dict)
                or not isinstance(aprobacion.get("id"), str)
                or not isinstance(aprobacion.get("ruta"), str)
                or not isinstance(aprobacion.get("diff"), str)
                or aprobacion.get("operacion") not in ("crear", "editar")
            ))
        ):
            raise ErrorCLI("La API devolvió una sesión inválida.")
        self.estado_sesion = estado
        self.plan = plan
        self.aprobacion_id = aprobacion["id"] if estado == "aprobacion" else None
        self.cantidad_mensajes_sesion = len(mensajes)
        self._mostrar_plan()
        if estado == "esperando":
            console.print(Panel(Text(pregunta["texto"]), title="Pregunta pendiente"))
        elif estado == "aprobacion":
            console.print(Panel(
                Syntax(aprobacion["diff"] or "(archivo vacío)", "diff", word_wrap=True),
                title=f"Propuesta: {escape(aprobacion['operacion'])} {escape(aprobacion['ruta'])}",
            ))
            console.print("Revisa el cambio completo y usa /aprobar o /rechazar.")
        elif estado == "lista" and mensajes:
            ultimo = mensajes[-1]
            if isinstance(ultimo, dict) and ultimo.get("role") == "assistant" and isinstance(ultimo.get("content"), str):
                _encabezado(self.agente or "Asistente", "bold cyan")
                console.print(Markdown(ultimo["content"]))
        elif estado in ("ejecutando", "interrumpida"):
            _aviso(f"Sesión {estado}; no se reintentará automáticamente.")

    def _decidir_cambio(self, aprobada):
        if not self.sesion_id or self.estado_sesion != "aprobacion" or not self.aprobacion_id:
            _aviso("No hay ningún cambio pendiente de aprobación.")
            return
        accion = "aplicar" if aprobada else "rechazar"
        if not self._confirmar(f"¿Confirmas {accion} este cambio?"):
            return
        ruta = "/agent/sessions/" + quote(self.sesion_id, safe="") + "/approval"
        try:
            resultado = self.api.enviar_json(
                ruta, {"id": self.aprobacion_id, "aprobada": aprobada},
            )
            self._mostrar_sesion(resultado)
        except (ErrorCLI, KeyboardInterrupt) as error:
            if isinstance(error, ErrorCLI):
                _error_ui(str(error))
            _aviso("Comprueba /sesion abrir ID antes de volver a intentarlo.")

    def _mostrar_plan(self):
        if not self.plan:
            console.print("[dim]Sin plan publicado.[/dim]")
            return
        tabla = Table(title="Plan de la tarea")
        tabla.add_column("Estado")
        tabla.add_column("Paso")
        for paso in self.plan:
            tabla.add_row(paso["estado"], Text(paso["descripcion"]))
        console.print(tabla)

    def _comando_sesion(self, argumento):
        accion, _, identificador = argumento.partition(" ")
        identificador = identificador.strip()
        if accion in ("crear", "create"):
            if identificador or self.sesion_id or self.mensajes or self.pendiente:
                raise ErrorCLI("Usa /nuevo antes de crear una sesión y no añadas argumentos.")
            if self._requiere_workspace() and not self.workspace_id:
                raise ErrorCLI("La skill de archivos requiere un workspace. Usa /workspace.")
            if self.compactar:
                raise ErrorCLI("Desactiva la compactación antes de crear una sesión guardada.")
            datos = self.api.enviar_json("/agent/sessions", {
                "agente": self.agente, "skills": list(self._skills_activas()),
                "workspace_id": self.workspace_id,
            })
            if not isinstance(datos.get("id"), str):
                raise ErrorCLI("La API devolvió un identificador de sesión inválido.")
            self.sesion_id = datos["id"]
            console.print(f"Sesión creada: {escape(self.sesion_id)}")
            self._mostrar_sesion(datos)
        elif accion in ("listar", "list") and not identificador:
            datos = self.api.obtener_json("/agent/sessions")
            sesiones = datos.get("sesiones")
            if not isinstance(sesiones, list):
                raise ErrorCLI("La API devolvió una lista de sesiones inválida.")
            tabla = Table(title="Sesiones guardadas")
            for titulo in ("ID", "Agente", "Estado", "Actualizada"):
                tabla.add_column(titulo)
            for item in sesiones:
                if not isinstance(item, dict) or any(
                    not isinstance(item.get(clave), str) for clave in ("id", "agente", "estado", "actualizado")
                ):
                    raise ErrorCLI("La API devolvió una sesión inválida.")
                tabla.add_row(*(Text(item[clave]) for clave in ("id", "agente", "estado", "actualizado")))
            console.print(tabla)
        elif accion in ("abrir", "open") and identificador:
            if (self.mensajes or self.sesion_id) and not self._confirmar("¿Cambiar de conversación?"):
                return
            datos = self.api.obtener_json("/agent/sessions/" + quote(identificador, safe=""))
            agente = datos.get("agente")
            skills = datos.get("skills")
            workspace = datos.get("workspace_id")
            if (
                datos.get("id") != identificador or not isinstance(agente, str)
                or (skills is not None and (not isinstance(skills, list) or not all(isinstance(s, str) for s in skills)))
                or (workspace is not None and not isinstance(workspace, str))
            ):
                raise ErrorCLI("La API devolvió una sesión inválida.")
            self._mostrar_sesion(datos)
            self._cargar_datos_agente(agente)
            self.agente = agente
            self.skills_override = skills
            self.workspace_id = workspace
            self.mensajes = []
            self.pendiente = False
            self.compactar = False
            self.sesion_id = identificador
            console.print(f"Sesión abierta: {escape(identificador)}")
        elif accion in ("eliminar", "delete") and identificador:
            if self._confirmar("¿Eliminar permanentemente la sesión guardada?"):
                self.api.eliminar_json("/agent/sessions/" + quote(identificador, safe=""))
                if self.sesion_id == identificador:
                    self.sesion_id = None
                    self.estado_sesion = None
                    self.plan = []
                    self.cantidad_mensajes_sesion = 0
                    self.aprobacion_id = None
                console.print("Sesión eliminada.")
        else:
            _aviso("Usa /sesion crear, listar, abrir ID o eliminar ID.")

    def _comando(self, entrada):
        nombre, _, argumento = entrada.partition(" ")
        argumento = argumento.strip()
        comando = COMANDOS_POR_ALIAS.get(nombre)
        if comando is None:
            sugerencias = difflib.get_close_matches(nombre, COMANDOS_POR_ALIAS, n=1, cutoff=0.6)
            mensaje = "Comando desconocido. Usa /help."
            if sugerencias:
                mensaje += f" ¿Quisiste decir {sugerencias[0]}?"
            _error_ui(mensaje)
            return True
        try:
            return getattr(self, comando.manejador)(argumento) is not False
        except (ErrorCLI, httpx.HTTPError) as error:
            _error_ui(str(error))
        return True

    def _cmd_help(self, argumento):
        self._ayuda()

    def _cmd_exit(self, argumento):
        if self.mensajes and self.sesion_id is None and not self._confirmar(
            "¿Salir? Se perderá el historial y cualquier turno pendiente."
        ):
            return True
        return False

    def _cmd_new(self, argumento):
        if (self.mensajes or self.sesion_id) and not self._confirmar("¿Iniciar una conversación nueva?"):
            return
        self.mensajes = []
        self.pendiente = False
        self.sesion_id = None
        self.estado_sesion = None
        self.plan = []
        self.cantidad_mensajes_sesion = 0
        self.aprobacion_id = None
        self.ultimo_uso = None
        self.ultima_duracion = None
        console.print("Conversación nueva.")

    def _cmd_discard(self, argumento):
        if not self.pendiente:
            _aviso("No hay un turno pendiente para descartar.")
        elif self._confirmar("¿Descartar el mensaje pendiente? Las skills ya ejecutadas no se deshacen."):
            self.mensajes.pop()
            self.pendiente = False
            console.print("Turno descartado; se conservó el historial anterior.")

    def _cmd_retry(self, argumento):
        if argumento or not self.pendiente:
            _aviso("No hay un turno pendiente para reintentar.")
        elif self._confirmar("Se usarán las opciones actuales y la API podría repetir skills. ¿Reintentar?"):
            self._enviar_turno()

    def _cmd_agent(self, argumento):
        if self.sesion_id:
            _aviso("Usa /nuevo para salir de la sesión antes de cambiar de agente.")
        elif self.pendiente:
            _aviso("Resuelve el turno pendiente con /retry o /discard antes de cambiar de agente.")
        else:
            self._cambiar_agente(argumento or None)

    def _cmd_paste(self, argumento):
        if argumento:
            _aviso("Usa /paste sin argumentos.")
        else:
            self._pegar_mensaje()

    def _cmd_skills(self, argumento):
        if self.sesion_id:
            _aviso("Usa /nuevo antes de cambiar las skills de una sesión.")
        else:
            self._comando_skills(argumento)

    def _cmd_workspace(self, argumento):
        if self.sesion_id:
            _aviso("Usa /nuevo antes de cambiar el workspace de una sesión.")
        else:
            self._comando_workspace(argumento)

    def _cmd_compact(self, argumento):
        if self.sesion_id:
            _aviso("La compactación no está disponible en sesiones guardadas.")
        else:
            self._comando_compactar(argumento)

    def _cmd_status(self, argumento):
        self._mostrar_estado()

    def _cmd_session(self, argumento):
        self._comando_sesion(argumento)

    def _cmd_plan(self, argumento):
        self._mostrar_plan()

    def _cmd_aprobar(self, argumento):
        self._decidir_cambio(True)

    def _cmd_rechazar(self, argumento):
        self._decidir_cambio(False)

    def _cambiar_agente(self, solicitado):
        anterior = self.agente
        self.agentes = self._cargar_agentes()
        elegido = self._elegir_agente(solicitado)
        if elegido is None or elegido == anterior:
            return
        if self.mensajes and not self._confirmar("Cambiar de agente y borrar el historial actual?"):
            return
        self._cargar_datos_agente(elegido)
        self.agente = elegido
        self.mensajes = []
        self.pendiente = False
        self.ultimo_uso = None
        self.ultima_duracion = None
        self._mostrar_seleccion()

    def _comando_skills(self, argumento):
        self._actualizar_skills()
        if not argumento:
            tabla = Table(title="Skills (máximo dos en una solicitud)", header_style="bold cyan")
            tabla.add_column("#", style="green")
            tabla.add_column("Estado")
            tabla.add_column("ID")
            tabla.add_column("Nombre")
            tabla.add_column("Habilitada")
            activas = set(self._skills_activas())
            skills = list(self.catalogo_skills.values())
            for indice, skill in enumerate(skills, 1):
                tabla.add_row(
                    str(indice),
                    "activa" if skill["id"] in activas else "",
                    Text(skill["id"]), Text(skill["nombre"]),
                    "sí" if skill["habilitada"] else "no",
                )
            console.print(tabla)
            console.print("Usa /skills ID para alternar, /skills off para ninguna o /skills reset para usar el agente.")
            if not skills:
                _aviso("No hay skills disponibles.")
                return
            argumento = self._elegir_id(skills, "Skill para alternar")
            if argumento is None:
                return
        if argumento == "reset":
            self.skills_override = None
        elif argumento == "off":
            self.skills_override = []
        else:
            actuales = list(self._skills_activas())
            if argumento in actuales:
                actuales.remove(argumento)
            else:
                actuales.append(argumento)
            self.skills_override = self._validar_skills(actuales)
        self._mostrar_seleccion()
        if self.pendiente:
            _aviso("El turno sigue pendiente; /retry usará estas skills tras confirmar.")

    def _comando_workspace(self, argumento):
        datos = self.api.obtener_json("/agent/workspaces")
        workspaces = datos.get("workspaces")
        if not isinstance(workspaces, list) or not all(
            isinstance(item, dict) and isinstance(item.get("id"), str)
            and isinstance(item.get("nombre"), str) for item in workspaces
        ):
            raise ErrorCLI("La API devolvió un catálogo de workspaces inválido.")
        self.workspaces = workspaces
        if not argumento:
            tabla = Table(title="Workspaces", header_style="bold cyan")
            tabla.add_column("#", style="green")
            tabla.add_column("ID")
            tabla.add_column("Nombre")
            for indice, item in enumerate(workspaces, 1):
                tabla.add_row(str(indice), Text(item["id"]), Text(item["nombre"]))
            console.print(tabla)
            console.print("Usa /workspace ID para seleccionar uno.")
            if not workspaces:
                _aviso("No hay workspaces disponibles.")
                return
            argumento = self._elegir_id(workspaces, "Workspace")
            if argumento is None:
                return
        seleccionado = next((item for item in workspaces if item["id"] == argumento), None)
        if seleccionado is None:
            raise ErrorCLI(f"No existe el workspace '{argumento}'.")
        self.workspace_id = argumento
        self._mostrar_seleccion()
        if self.pendiente:
            _aviso("El turno sigue pendiente; /retry usará este workspace tras confirmar.")

    def _comando_compactar(self, argumento):
        argumento = {
            "activar": "on", "desactivar": "off",
        }.get(argumento.lower(), argumento.lower())
        if argumento not in ("on", "off"):
            _aviso("Usa /compactar activar o /compactar desactivar.")
        else:
            self.compactar = argumento == "on"
            console.print(f"Compactación explícita: {'activada' if self.compactar else 'desactivada'}.")
            if self.pendiente:
                _aviso("El turno sigue pendiente; /retry usará este ajuste tras confirmar.")

    def _mostrar_estado(self):
        tabla = Table(title="Estado de la sesión", show_header=False)
        tabla.add_column("Campo", style="cyan")
        tabla.add_column("Valor")
        tabla.add_row("API", Text(self.api.base_url))
        tabla.add_row("Agente", Text(self.agente))
        tabla.add_row("Sesión guardada", Text(self.sesion_id or "ninguna"))
        if self.sesion_id:
            tabla.add_row("Estado de sesión", Text(self.estado_sesion or "desconocido"))
        tabla.add_row("Skills", Text(", ".join(self._skills_activas()) or "ninguna"))
        tabla.add_row("Workspace", Text(self.workspace_id or "ninguno"))
        tabla.add_row("Mensajes", str(self.cantidad_mensajes_sesion if self.sesion_id else len(self.mensajes)))
        tabla.add_row("Turno pendiente", "sí" if self.pendiente else "no")
        tabla.add_row("Compactación", "activada" if self.compactar else "desactivada")
        tabla.add_row(
            "Última duración",
            f"{self.ultima_duracion:.1f} s" if self.ultima_duracion is not None else "no disponible",
        )
        total = self.ultimo_uso.get("total_tokens") if self.ultimo_uso else None
        tabla.add_row("Tokens última respuesta", str(total) if type(total) is int else "no disponible")
        console.print(tabla)

    @staticmethod
    def _confirmar(pregunta):
        return Prompt.ask(
            f"[bold cyan]Confirmación:[/bold cyan] {escape(pregunta)}",
            choices=["s", "n"], default="n",
        ).lower() == "s"

    @staticmethod
    def _ayuda():
        console.print("[bold]Comandos[/bold]")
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
    parser.add_argument(
        "--skill", action="append", dest="skills",
        help="Skill habilitada para esta sesión; puede repetirse hasta dos veces.",
    )
    args = parser.parse_args(argv)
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
                        ChatCLI(api, args.agent, args.workspace, args.skills).ejecutar()
                    return 0
                except ErrorAutenticacion as error:
                    _error_ui(str(error))
                    console.print("Introduce la API key para este servidor; no se guardará.")
                    clave = Prompt.ask("API key (Enter cancela)", password=True, default="")
                    if not clave:
                        return 1
                except (ErrorCLI, httpx.HTTPError) as error:
                    _error_ui(str(error))
                    if args.server is not None:
                        return 1
                    console.print("Elige otro servidor o usa Ctrl+C para salir.")
                    servidor = None
                    break
    except (EOFError, KeyboardInterrupt):
        console.print("\nCLI cancelado.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
