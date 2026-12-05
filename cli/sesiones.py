"""Gestión de sesiones y aprobaciones del CLI."""

from urllib.parse import quote

from rich.markdown import Markdown
from rich.markup import escape
from rich.panel import Panel
from rich.syntax import Syntax
from rich.table import Table
from rich.text import Text

from cli.cliente_api import ErrorCLI
from cli import tema
from cli.vista import MarkdownChat


class SesionesCLI:
    def _enviar_turno_sesion(self, texto):
        espera = self._consola.status("Procesando sesión...", spinner="dots")
        espera.start()
        try:
            datos = self.api.enviar_json(
                "/agent/sessions/" + quote(self.sesion_id, safe="") + "/turn",
                {"mensaje": texto},
            )
        except KeyboardInterrupt:
            self._aviso("Solicitud interrumpida; el servidor podría seguir ejecutándola.")
            self._aviso("Consulta /sesion abrir ID para revisar el estado antes de continuar.")
            return
        except ErrorCLI as error:
            self._error_ui(str(error))
            self._aviso("Consulta /sesion abrir ID para revisar el estado antes de continuar.")
            return
        finally:
            espera.stop()
        try:
            self._mostrar_sesion(datos)
        except ErrorCLI as error:
            self._error_ui(str(error))
            self._aviso("Consulta /sesion abrir ID para revisar el estado antes de continuar.")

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
            self._consola.print(Panel(Text(pregunta["texto"]), title="Pregunta pendiente"))
        elif estado == "aprobacion":
            self._consola.print(Panel(
                Syntax(aprobacion["diff"] or "(archivo vacío)", "diff", theme=tema.CODIGO,
                       word_wrap=True, line_numbers=True),
                title=f"Propuesta: {escape(aprobacion['operacion'])} {escape(aprobacion['ruta'])}",
            ))
            self._informacion("Revisa el cambio completo y usa /aprobar o /rechazar.")
        elif estado == "lista" and mensajes:
            ultimo = mensajes[-1]
            if isinstance(ultimo, dict) and ultimo.get("role") == "assistant" and isinstance(ultimo.get("content"), str):
                self._encabezado(self.agente or "Asistente", tema.ASISTENTE)
                self._consola.print(MarkdownChat(ultimo["content"], code_theme=tema.CODIGO))
        elif estado in ("ejecutando", "interrumpida"):
            self._aviso(f"Sesión {estado}; no se reintentará automáticamente.")

    def _decidir_cambio(self, aprobada):
        if not self.sesion_id or self.estado_sesion != "aprobacion" or not self.aprobacion_id:
            self._aviso("No hay ningún cambio pendiente de aprobación.")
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
                self._error_ui(str(error))
            self._aviso("Comprueba /sesion abrir ID antes de volver a intentarlo.")

    def _mostrar_plan(self):
        if not self.plan:
            self._consola.print(Text("Sin plan publicado.", style=tema.ATENUADO))
            return
        tabla = Table(title="Plan de la tarea", **tema.OPCIONES_TABLA)
        tabla.add_column("Estado")
        tabla.add_column("Paso")
        for paso in self.plan:
            tabla.add_row(paso["estado"], Text(paso["descripcion"]))
        self._consola.print(tabla)

    def _comando_sesion(self, argumento):
        accion, _, identificador = argumento.partition(" ")
        identificador = identificador.strip()
        if accion in ("crear", "create"):
            self._sesion_crear(identificador)
        elif accion in ("listar", "list") and not identificador:
            self._sesion_listar()
        elif accion in ("abrir", "open") and identificador:
            self._sesion_abrir(identificador)
        elif accion in ("eliminar", "delete") and identificador:
            self._sesion_eliminar(identificador)
        else:
            self._aviso("Usa /sesion crear, listar, abrir ID o eliminar ID.")

    def _sesion_crear(self, identificador):
        if identificador or self.sesion_id or self.mensajes or self.pendiente:
            raise ErrorCLI("Usa /nuevo antes de crear una sesión y no añadas argumentos.")
        if self._requiere_workspace() and not self.workspace_id:
            self._aviso("Sin workspace no hay acceso a archivos; selecciónalo antes de crear la sesión si lo necesitas.")
        if self.compactar:
            raise ErrorCLI("Desactiva la compactación antes de crear una sesión guardada.")
        datos = self.api.enviar_json("/agent/sessions", {
            "agente": self.agente, "skills": list(self._skills_activas()),
            "workspace_id": self.workspace_id, "modo": self.modo,
        })
        if not isinstance(datos.get("id"), str):
            raise ErrorCLI("La API devolvió un identificador de sesión inválido.")
        self.sesion_id = datos["id"]
        self._exito(f"Sesión creada: {escape(self.sesion_id)}")
        self._mostrar_sesion(datos)

    def _sesion_listar(self):
        datos = self.api.obtener_json("/agent/sessions")
        sesiones = datos.get("sesiones")
        if not isinstance(sesiones, list):
            raise ErrorCLI("La API devolvió una lista de sesiones inválida.")
        tabla = Table(title="Sesiones guardadas", **tema.OPCIONES_TABLA)
        for titulo in ("ID", "Agente", "Estado", "Actualizada"):
            tabla.add_column(titulo)
        for item in sesiones:
            if not isinstance(item, dict) or any(
                not isinstance(item.get(clave), str) for clave in ("id", "agente", "estado", "actualizado")
            ):
                raise ErrorCLI("La API devolvió una sesión inválida.")
            tabla.add_row(*(Text(item[clave]) for clave in ("id", "agente", "estado", "actualizado")))
        self._consola.print(tabla)

    def _sesion_abrir(self, identificador):
        if (self.mensajes or self.sesion_id) and not self._confirmar("¿Cambiar de conversación?"):
            return
        datos = self.api.obtener_json("/agent/sessions/" + quote(identificador, safe=""))
        agente = datos.get("agente")
        skills = datos.get("skills")
        workspace = datos.get("workspace_id")
        modo = datos.get("modo", "agente")
        if (
            datos.get("id") != identificador or not isinstance(agente, str)
            or (skills is not None and (not isinstance(skills, list) or not all(isinstance(s, str) for s in skills)))
            or (workspace is not None and not isinstance(workspace, str))
            or modo not in ("agente", "planificacion")
        ):
            raise ErrorCLI("La API devolvió una sesión inválida.")
        self._mostrar_sesion(datos)
        self._cargar_datos_agente(agente)
        self.agente = agente
        self.skills_override = skills
        self.workspace_id = workspace
        self.modo = modo
        self.mensajes = []
        self.pendiente = False
        self.compactar = False
        self.sesion_id = identificador
        self._exito(f"Sesión abierta: {escape(identificador)}")

    def _sesion_eliminar(self, identificador):
        if self._confirmar("¿Eliminar permanentemente la sesión guardada?"):
            self.api.eliminar_json("/agent/sessions/" + quote(identificador, safe=""))
            if self.sesion_id == identificador:
                self.sesion_id = None
                self.estado_sesion = None
                self.plan = []
                self.cantidad_mensajes_sesion = 0
                self.aprobacion_id = None
            self._exito("Sesión eliminada.")
