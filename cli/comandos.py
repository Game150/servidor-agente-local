"""Registro de comandos del CLI."""

from dataclasses import dataclass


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
    Comando("/new", ("/nuevo",), "Inicia otra conversación.", "", "_cmd_new"),
    Comando("/clear", ("/limpiar",), "Limpia la pantalla sin borrar la conversación.", "", "_cmd_clear"),
    Comando("/discard", ("/descartar",), "Descarta el turno pendiente.", "", "_cmd_discard"),
    Comando("/retry", ("/reintentar",), "Reintenta el turno pendiente.", "", "_cmd_retry"),
    Comando("/agent", ("/agente",), "Elige un agente.", "[ID]", "_cmd_agent"),
    Comando("/mode", ("/modo",), "Elige el modo de trabajo.", "agente|planificacion", "_cmd_mode"),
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
