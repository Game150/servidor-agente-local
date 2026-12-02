"""Normalización de separadores para rutas configuradas en distintos sistemas."""
import os
from pathlib import Path, PureWindowsPath


class RutaPortable:
    """Convierte rutas con `/` o `\\` a un `Path` del sistema actual."""

    @staticmethod
    def normalizar(ruta: str | os.PathLike[str]) -> str:
        """Devuelve la ruta con separadores `/`, válidos también en Windows."""
        return os.fspath(ruta).replace("\\", "/")

    @classmethod
    def convertir(cls, ruta: str | os.PathLike[str]) -> Path:
        """Convierte una ruta y rechaza unidades Windows que no existen en POSIX."""
        texto = os.fspath(ruta)
        if os.name != "nt" and PureWindowsPath(texto).drive:
            raise ValueError("Una ruta con unidad de Windows no es válida en este sistema.")
        return Path(cls.normalizar(texto))
