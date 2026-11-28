"""Catálogo local de proyectos permitidos para la búsqueda de código."""

import re
from dataclasses import dataclass
from pathlib import Path

import yaml


class ProyectoNoSeleccionado(ValueError):
    pass


@dataclass(frozen=True)
class CatalogoProyectos:
    rutas: dict[str, Path]
    predeterminado: str | None
    configurado: bool

    def seleccionar(self, nombre: str | None) -> str:
        elegido = self.predeterminado if nombre is None else nombre
        if elegido is None:
            raise ProyectoNoSeleccionado(
                f"No hay proyecto seleccionado. Elige uno: {', '.join(self.rutas) or '(ninguno)'}."
            )
        if not isinstance(elegido, str) or elegido not in self.rutas:
            raise ValueError(f"Proyecto inválido. Nombres válidos: {', '.join(self.rutas) or '(ninguno)'}.")
        return elegido

    def directorio_indice(self, nombre: str, raiz: Path) -> Path:
        if nombre == self.predeterminado:
            return raiz
        return raiz / ("proyecto-" + nombre.lower())


def cargar_proyectos(archivo: Path, workspace: Path | None) -> CatalogoProyectos:
    if not archivo.exists():
        return CatalogoProyectos(
            {"predeterminado": workspace} if workspace is not None else {},
            "predeterminado" if workspace is not None else None,
            False,
        )
    with archivo.open(encoding="utf-8") as entrada:
        datos = yaml.safe_load(entrada)
    if not isinstance(datos, dict) or set(datos) != {"predeterminado", "proyectos"}:
        raise ValueError("proyectos.yaml debe contener predeterminado y proyectos.")
    lista = datos["proyectos"]
    if not isinstance(lista, list) or not lista:
        raise ValueError("proyectos.yaml debe contener una lista de proyectos no vacía.")
    rutas = {}
    nombres_normalizados = set()
    for entrada in lista:
        if not isinstance(entrada, dict) or set(entrada) != {"nombre", "ruta"}:
            raise ValueError("Cada proyecto debe contener nombre y ruta.")
        nombre, ruta = entrada["nombre"], entrada["ruta"]
        if (
            not isinstance(nombre, str)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", nombre)
            or nombre.lower() in nombres_normalizados
        ):
            raise ValueError(f"Nombre de proyecto inválido o duplicado: {nombre!r}.")
        if not isinstance(ruta, str) or not ruta.strip() or not Path(ruta).is_absolute():
            raise ValueError(f"La ruta de {nombre} debe ser absoluta.")
        nombres_normalizados.add(nombre.lower())
        rutas[nombre] = Path(ruta)
    catalogo = CatalogoProyectos(rutas, datos["predeterminado"], True)
    if catalogo.predeterminado is not None:
        catalogo.seleccionar(None)
    return catalogo
