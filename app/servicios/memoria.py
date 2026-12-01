"""Persistencia local de recuerdos con búsqueda textual, sin embeddings."""
import asyncio
import json
import sqlite3
import unicodedata
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from app.nucleo import config
from app.nucleo.registro import logger


class ErrorMemoria(Exception):
    """Error al leer o modificar la base persistente de recuerdos."""


class RepositorioMemoria:
    """Almacena recuerdos separados por agente y tipo en una base SQLite local."""

    def __init__(self, ruta: Path):
        self.ruta = ruta

    def _conexion(self):
        self.ruta.parent.mkdir(parents=True, exist_ok=True)
        conexion = sqlite3.connect(self.ruta, timeout=5)
        conexion.row_factory = sqlite3.Row
        conexion.execute("""
            CREATE TABLE IF NOT EXISTS recuerdos (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                agente TEXT NOT NULL,
                tipo TEXT NOT NULL CHECK (tipo IN ('corto', 'largo')),
                contenido TEXT NOT NULL,
                metadatos TEXT NOT NULL,
                creado TEXT NOT NULL,
                actualizado TEXT NOT NULL
            )
        """)
        conexion.execute(
            "CREATE INDEX IF NOT EXISTS recuerdos_agente_tipo ON recuerdos(agente, tipo, id)"
        )
        return conexion

    @staticmethod
    def _formatear(fila):
        return {
            "id": fila["id"],
            "agente": fila["agente"],
            "tipo": fila["tipo"],
            "contenido": fila["contenido"],
            "metadatos": json.loads(fila["metadatos"]),
            "creado": fila["creado"],
            "actualizado": fila["actualizado"],
        }

    def guardar(self, agente, contenido, tipo, metadatos):
        ahora = datetime.now(timezone.utc).isoformat()
        try:
            with closing(self._conexion()) as conexion, conexion:
                cursor = conexion.execute(
                    "INSERT INTO recuerdos(agente,tipo,contenido,metadatos,creado,actualizado) "
                    "VALUES(?,?,?,?,?,?)",
                    (agente, tipo, contenido, json.dumps(metadatos, ensure_ascii=False), ahora, ahora),
                )
                fila = conexion.execute("SELECT * FROM recuerdos WHERE id=?", (cursor.lastrowid,)).fetchone()
                return self._formatear(fila)
        except sqlite3.Error as fallo:
            logger.exception("No se pudo guardar un recuerdo.")
            raise ErrorMemoria("No se pudo guardar el recuerdo.") from fallo

    def listar(self, agente, tipo, limite, desplazamiento):
        try:
            with closing(self._conexion()) as conexion, conexion:
                filas = conexion.execute(
                    "SELECT * FROM recuerdos WHERE agente=? AND (? IS NULL OR tipo=?) "
                    "ORDER BY actualizado DESC,id DESC LIMIT ? OFFSET ?",
                    (agente, tipo, tipo, limite, desplazamiento),
                ).fetchall()
                return [self._formatear(fila) for fila in filas]
        except sqlite3.Error as fallo:
            logger.exception("No se pudo listar recuerdos.")
            raise ErrorMemoria("No se pudo consultar la memoria.") from fallo

    def obtener(self, identificador):
        try:
            with closing(self._conexion()) as conexion, conexion:
                fila = conexion.execute(
                    "SELECT * FROM recuerdos WHERE id=?", (identificador,),
                ).fetchone()
                return self._formatear(fila) if fila else None
        except sqlite3.Error as fallo:
            logger.exception("No se pudo consultar un recuerdo.")
            raise ErrorMemoria("No se pudo consultar el recuerdo.") from fallo

    def buscar(self, agente, consulta, tipo, limite):
        palabras = _normalizar(consulta).split()
        try:
            with closing(self._conexion()) as conexion, conexion:
                filas = conexion.execute(
                    "SELECT * FROM recuerdos WHERE agente=? AND (? IS NULL OR tipo=?) "
                    "ORDER BY actualizado DESC LIMIT 10000",
                    (agente, tipo, tipo),
                ).fetchall()
        except sqlite3.Error as fallo:
            logger.exception("No se pudo buscar en la memoria.")
            raise ErrorMemoria("No se pudo buscar en la memoria.") from fallo
        resultados = []
        for fila in filas:
            contenido = _normalizar(fila["contenido"])
            coincidencias = sum(palabra in contenido for palabra in palabras)
            if coincidencias:
                recuerdo = self._formatear(fila)
                recuerdo["coincidencias"] = coincidencias
                resultados.append(recuerdo)
        resultados.sort(key=lambda item: item["actualizado"], reverse=True)
        resultados.sort(key=lambda item: item["coincidencias"], reverse=True)
        return resultados[:limite]

    def actualizar(self, identificador, cambios):
        existentes = self.obtener(identificador)
        if existentes is None:
            return None
        contenido = cambios.get("contenido", existentes["contenido"])
        tipo = cambios.get("tipo", existentes["tipo"])
        metadatos = cambios.get("metadatos", existentes["metadatos"])
        ahora = datetime.now(timezone.utc).isoformat()
        try:
            with closing(self._conexion()) as conexion, conexion:
                conexion.execute(
                    "UPDATE recuerdos SET contenido=?,tipo=?,metadatos=?,actualizado=? WHERE id=?",
                    (contenido, tipo, json.dumps(metadatos, ensure_ascii=False), ahora, identificador),
                )
                fila = conexion.execute("SELECT * FROM recuerdos WHERE id=?", (identificador,)).fetchone()
                return self._formatear(fila)
        except sqlite3.Error as fallo:
            logger.exception("No se pudo actualizar un recuerdo.")
            raise ErrorMemoria("No se pudo actualizar el recuerdo.") from fallo

    def eliminar(self, identificador):
        try:
            with closing(self._conexion()) as conexion, conexion:
                cursor = conexion.execute("DELETE FROM recuerdos WHERE id=?", (identificador,))
                return cursor.rowcount > 0
        except sqlite3.Error as fallo:
            logger.exception("No se pudo eliminar un recuerdo.")
            raise ErrorMemoria("No se pudo eliminar el recuerdo.") from fallo


def _normalizar(texto):
    sin_acentos = unicodedata.normalize("NFD", texto.casefold())
    return "".join(caracter for caracter in sin_acentos if unicodedata.category(caracter) != "Mn")


repositorio = RepositorioMemoria(config.DATA_DIR / "memoria.sqlite3")


async def ejecutar(operacion, *argumentos):
    """Ejecuta una operación SQLite fuera del event loop."""
    try:
        return await asyncio.to_thread(getattr(repositorio, operacion), *argumentos)
    except ErrorMemoria:
        raise
    except OSError as fallo:
        logger.exception("No se pudo acceder al almacenamiento de memoria.")
        raise ErrorMemoria("No se pudo acceder al almacenamiento de memoria.") from fallo
