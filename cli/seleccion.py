"""Selección de agente, skills y workspace."""

from urllib.parse import quote

from rich.markup import escape
from rich.prompt import Prompt
from rich.table import Table
from rich.text import Text

from cli.cliente_api import ErrorCLI
from cli import tema


class SeleccionCLI:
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
        self._mostrar_tabla_agentes()
        return self._elegir_id(self.agentes, "Agente")

    def _mostrar_tabla_agentes(self):
        tabla = Table(title="Agentes", **tema.OPCIONES_TABLA)
        tabla.add_column("#", style=tema.USUARIO)
        tabla.add_column("ID")
        for indice, item in enumerate(self.agentes, 1):
            tabla.add_row(str(indice), Text(item["id"]))
        self._consola.print(tabla)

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
        self._consola.print(
            f"[{tema.ACENTO}]Agente:[/{tema.ACENTO}] {escape(self.agente)}"
            f"  [{tema.ACENTO}]Workspace:[/{tema.ACENTO}] {escape(self.workspace_id or 'ninguno')}"
        )
        activas = ", ".join(self._skills_activas()) or "ninguna"
        self._consola.print(f"[{tema.ACENTO}]Skills:[/{tema.ACENTO}] {escape(activas)}")
        if self.workspace_id and not self._requiere_workspace():
            self._aviso(
                "El workspace no da acceso a archivos por sí solo. "
                "Activa la skill archivos con /habilidades."
            )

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
            tabla = Table(title="Skills (máximo dos en una solicitud)", **tema.OPCIONES_TABLA)
            tabla.add_column("#", style=tema.USUARIO)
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
            self._consola.print(tabla)
            self._informacion("Usa /skills ID para alternar, /skills off para ninguna o /skills reset para usar el agente.")
            if not skills:
                self._aviso("No hay skills disponibles.")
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
            self._aviso("El turno sigue pendiente; /retry usará estas skills tras confirmar.")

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
            tabla = Table(title="Workspaces", **tema.OPCIONES_TABLA)
            tabla.add_column("#", style=tema.USUARIO)
            tabla.add_column("ID")
            tabla.add_column("Nombre")
            for indice, item in enumerate(workspaces, 1):
                tabla.add_row(str(indice), Text(item["id"]), Text(item["nombre"]))
            self._consola.print(tabla)
            self._informacion("Usa /workspace ID para seleccionar uno.")
            if not workspaces:
                self._aviso("No hay workspaces disponibles.")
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
            self._aviso("El turno sigue pendiente; /retry usará este workspace tras confirmar.")

    def _comando_compactar(self, argumento):
        argumento = {
            "activar": "on", "desactivar": "off",
        }.get(argumento.lower(), argumento.lower())
        if argumento not in ("on", "off"):
            self._aviso("Usa /compactar activar o /compactar desactivar.")
        else:
            self.compactar = argumento == "on"
            self._exito(f"Compactación explícita: {'activada' if self.compactar else 'desactivada'}.")
            if self.pendiente:
                self._aviso("El turno sigue pendiente; /retry usará este ajuste tras confirmar.")

    def _mostrar_estado(self):
        tabla = Table(title="Estado de la sesión", show_header=False, **tema.OPCIONES_TABLA)
        tabla.add_column("Campo", style=tema.ACENTO)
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
        self._consola.print(tabla)
