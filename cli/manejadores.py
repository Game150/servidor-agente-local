"""Despacho de comandos y operaciones del REPL."""

import difflib

import httpx

from cli.cliente_api import ErrorCLI
from cli.comandos import COMANDOS_POR_ALIAS


class ManejadoresCLI:
    def _comando(self, entrada):
        nombre, _, argumento = entrada.partition(" ")
        argumento = argumento.strip()
        comando = COMANDOS_POR_ALIAS.get(nombre)
        if comando is None:
            sugerencias = difflib.get_close_matches(nombre, COMANDOS_POR_ALIAS, n=1, cutoff=0.6)
            mensaje = "Comando desconocido. Usa /help."
            if sugerencias:
                mensaje += f" ¿Quisiste decir {sugerencias[0]}?"
            self._error_ui(mensaje)
            return True
        try:
            return getattr(self, comando.manejador)(argumento) is not False
        except (ErrorCLI, httpx.HTTPError) as error:
            self._error_ui(str(error))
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
        self._exito("Conversación nueva.")

    def _cmd_clear(self, argumento):
        if not self._consola.is_terminal:
            self._aviso("No se puede limpiar la pantalla sin una terminal.")
            return
        self._consola.clear()

    def _cmd_discard(self, argumento):
        if not self.pendiente:
            self._aviso("No hay un turno pendiente para descartar.")
        elif self._confirmar("¿Descartar el mensaje pendiente? Las skills ya ejecutadas no se deshacen."):
            self.mensajes.pop()
            self.pendiente = False
            self._exito("Turno descartado; se conservó el historial anterior.")

    def _cmd_retry(self, argumento):
        if argumento or not self.pendiente:
            self._aviso("No hay un turno pendiente para reintentar.")
        elif self._confirmar("Se usarán las opciones actuales y la API podría repetir skills. ¿Reintentar?"):
            self._enviar_turno()

    def _cmd_agent(self, argumento):
        if self.sesion_id:
            self._aviso("Usa /nuevo para salir de la sesión antes de cambiar de agente.")
        elif self.pendiente:
            self._aviso("Resuelve el turno pendiente con /retry o /discard antes de cambiar de agente.")
        else:
            self._cambiar_agente(argumento or None)

    def _cmd_mode(self, argumento):
        if self.sesion_id:
            self._aviso("Usa /nuevo antes de cambiar el modo de una sesión.")
        elif self.pendiente:
            self._aviso("Resuelve el turno pendiente antes de cambiar de modo.")
        elif argumento not in ("agente", "planificacion"):
            self._aviso("Usa /modo agente o /modo planificacion.")
        else:
            self.modo = argumento
            self._exito(f"Modo: {argumento}.")

    def _cmd_paste(self, argumento):
        if argumento:
            self._aviso("Usa /paste sin argumentos.")
        else:
            self._pegar_mensaje()

    def _cmd_skills(self, argumento):
        if self.sesion_id:
            self._aviso("Usa /nuevo antes de cambiar las skills de una sesión.")
        else:
            self._comando_skills(argumento)

    def _cmd_workspace(self, argumento):
        if self.sesion_id:
            self._aviso("Usa /nuevo antes de cambiar el workspace de una sesión.")
        else:
            self._comando_workspace(argumento)

    def _cmd_compact(self, argumento):
        if self.sesion_id:
            self._aviso("La compactación no está disponible en sesiones guardadas.")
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
