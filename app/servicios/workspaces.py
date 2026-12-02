"""Catálogo de directorios de trabajo permitidos para las skills de archivos."""
import os
import re
from dataclasses import dataclass
from pathlib import Path

import yaml

from app.nucleo import config
from app.nucleo.registro import logger
from app.nucleo.ruta_portable import RutaPortable


_ID = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


class ErrorWorkspace(Exception):
    """Error de configuración o selección de un directorio de trabajo."""

    def __init__(self, mensaje: str, estado: int = 400):
        super().__init__(mensaje)
        self.estado = estado


@dataclass(frozen=True)
class Workspace:
    """Workspace validado, con ruta canónica y nombre público."""

    id: str
    nombre: str
    ruta: Path


def _cargar() -> dict[str, Workspace]:
    archivo = config.WORKSPACES_CONFIG_PATH
    try:
        with archivo.open(encoding="utf-8") as entrada:
            datos = yaml.safe_load(entrada)
        if not isinstance(datos, dict) or set(datos) != {"workspaces"}:
            raise ValueError("La raíz debe contener solo workspaces.")
        elementos = datos["workspaces"]
        if not isinstance(elementos, list) or not elementos:
            raise ValueError("workspaces debe ser una lista no vacía.")
        resultado = {}
        for elemento in elementos:
            if not isinstance(elemento, dict) or set(elemento) != {"id", "nombre", "ruta"}:
                raise ValueError("Cada workspace requiere id, nombre y ruta.")
            identificador = elemento["id"]
            nombre = elemento["nombre"]
            ruta = elemento["ruta"]
            if (
                not isinstance(identificador, str) or not _ID.fullmatch(identificador)
                or identificador in resultado
                or not isinstance(nombre, str) or not nombre.strip()
                or not isinstance(ruta, str) or not ruta.strip()
            ):
                raise ValueError("Hay un workspace con valores inválidos o id duplicado.")
            ruta_expandida = RutaPortable.convertir(os.path.expandvars(ruta)).expanduser()
            if not ruta_expandida.is_absolute():
                ruta_expandida = archivo.parent / ruta_expandida
            ruta_resuelta = ruta_expandida.resolve(strict=True)
            if not ruta_resuelta.is_dir():
                raise ValueError(f"La ruta del workspace '{identificador}' no es una carpeta.")
            resultado[identificador] = Workspace(identificador, nombre.strip(), ruta_resuelta)
        return resultado
    except (OSError, UnicodeError, yaml.YAMLError, ValueError) as fallo:
        logger.exception("No se pudo cargar el catálogo de workspaces.")
        raise ErrorWorkspace("No se pudo cargar la configuración de workspaces.", 503) from fallo


def listar() -> list[dict[str, str]]:
    """Expone ids y nombres, nunca rutas del sistema."""
    return [
        {"id": workspace.id, "nombre": workspace.nombre}
        for workspace in _cargar().values()
    ]


def resolver(identificador: str | None) -> Workspace:
    """Resuelve un id registrado; nunca acepta rutas enviadas por el cliente."""
    if not isinstance(identificador, str) or not _ID.fullmatch(identificador):
        raise ErrorWorkspace("workspace_id debe ser un id registrado.")
    workspace = _cargar().get(identificador)
    if workspace is None:
        raise ErrorWorkspace("No existe el workspace solicitado.", 404)
    return workspace
