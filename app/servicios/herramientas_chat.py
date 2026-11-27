"""Herramientas locales del chat para proyectos configurados."""

import difflib
import io
import os
import stat
import tempfile
from pathlib import Path

from pypdf import PdfReader
from pypdf.errors import PdfReadError


LECTURA = ("listar_archivos", "buscar_texto", "leer_archivo")
ESCRITURA = "editar_archivo"
MAX_ARCHIVO = 256 * 1024
MAX_PDF = 10 * 1024 * 1024
MAX_RESULTADOS = 50
MAX_SALIDA = 12000
MAX_ARCHIVOS = 2000
MAX_BUSQUEDA = 4 * 1024 * 1024
DIRECTORIOS_EXCLUIDOS = {
    ".git", ".venv", "node_modules", "__pycache__", ".ssh", ".aws", ".gnupg", ".kube", ".azure",
}


class ArchivoNoTexto(ValueError):
    pass


def _esquema(nombre, descripcion, propiedades, requeridos):
    return {
        "type": "function",
        "function": {
            "name": nombre,
            "description": descripcion,
            "parameters": {
                "type": "object",
                "properties": propiedades,
                "required": requeridos,
                "additionalProperties": False,
            },
        },
    }


HERRAMIENTAS = {
    "listar_archivos": _esquema(
        "listar_archivos", "Lista rutas relativas de archivos del proyecto sin índice; úsala para localizar un nombre desconocido.",
        {"directorio": {"type": "string", "description": "Directorio relativo; usa '.' para la raíz."}},
        [],
    ),
    "buscar_texto": _esquema(
        "buscar_texto", "Busca texto literal en archivos UTF-8 del proyecto sin índice y devuelve rutas y líneas; no busca en PDF.",
        {"texto": {"type": "string"}, "directorio": {"type": "string"}},
        ["texto"],
    ),
    "leer_archivo": _esquema(
        "leer_archivo", "Lee texto UTF-8 o extrae texto de un PDF sin índice. Usa una ruta relativa; "
        "elige líneas o página tú mismo si el usuario no las indicó. En PDF, inicio y fin seleccionan "
        "líneas de la página indicada (primera por defecto); para continuar usa siguiente_pagina "
        "y empieza en la línea 1; si hay truncamiento usa siguiente_desplazamiento con el mismo rango. "
        "PDF escaneados requieren OCR.",
        {"ruta": {"type": "string"}, "inicio": {"type": "integer"}, "fin": {"type": "integer"},
         "pagina": {"type": "integer"}, "desplazamiento": {"type": "integer"}},
        ["ruta"],
    ),
    "editar_archivo": _esquema(
        "editar_archivo", "Propone reemplazar una única coincidencia exacta en un archivo existente; requiere aprobación.",
        {"ruta": {"type": "string"}, "antes": {"type": "string"}, "despues": {"type": "string"}},
        ["ruta", "antes", "despues"],
    ),
}


def herramientas_permitidas(skills, editar):
    permitidas = set(HERRAMIENTAS)
    if skills:
        permitidas &= {nombre for skill in skills.values() for nombre in skill.get("herramientas_chat", [])}
        if any(skill["modo"] == "lectura" for skill in skills.values()):
            permitidas.discard(ESCRITURA)
    if not editar:
        permitidas.discard(ESCRITURA)
    return frozenset(permitidas)


def _protegido(nombre):
    nombre = nombre.lower()
    return (
        nombre.startswith(".env")
        or nombre in DIRECTORIOS_EXCLUIDOS
        or nombre in {"id_rsa", "id_ed25519", "credentials", "credentials.json"}
        or nombre.endswith((".key", ".pem", ".pfx", ".p12"))
    )


def _enlace(ruta):
    datos = ruta.lstat()
    return stat.S_ISLNK(datos.st_mode) or bool(
        getattr(datos, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    )


class HerramientasProyecto:
    def __init__(self, raiz):
        self.raiz = Path(raiz).resolve(strict=True)
        if not self.raiz.is_dir():
            raise ValueError("El proyecto configurado no es un directorio.")

    def _ruta(self, ruta, directorio=False):
        if not isinstance(ruta, str) or not ruta:
            raise ValueError("La ruta debe ser relativa al proyecto.")
        relativa = Path(ruta)
        if relativa.is_absolute() or relativa.drive or ".." in relativa.parts or any(
            _protegido(parte) or ":" in parte for parte in relativa.parts
        ):
            raise ValueError("Ruta no permitida dentro del proyecto.")
        actual = self.raiz
        for parte in relativa.parts:
            actual = actual / parte
            if _enlace(actual):
                raise ValueError("No se permiten enlaces ni puntos de unión.")
        resuelta = actual.resolve(strict=True)
        if not resuelta.is_relative_to(self.raiz):
            raise ValueError("La ruta está fuera del proyecto.")
        if directorio and not resuelta.is_dir():
            raise ValueError("La ruta no es un directorio.")
        if not directorio and not resuelta.is_file():
            raise ValueError("La ruta no es un archivo.")
        return resuelta

    def _archivos(self, directorio):
        raiz = self._ruta(directorio, directorio=True)

        def error_recorrido(error):
            raise error

        cantidad = 0
        for carpeta, directorios, archivos in os.walk(raiz, followlinks=False, onerror=error_recorrido):
            cantidad += 1
            if cantidad > MAX_ARCHIVOS:
                yield None
                return
            base = Path(carpeta)
            directorios[:] = sorted(
                nombre for nombre in directorios
                if not _protegido(nombre) and not _enlace(base / nombre)
            )
            for nombre in sorted(archivos):
                if _protegido(nombre) or _enlace(base / nombre):
                    continue
                cantidad += 1
                if cantidad > MAX_ARCHIVOS:
                    yield None
                    return
                yield (base / nombre).relative_to(self.raiz).as_posix()

    def _leer_bytes(self, ruta, maximo):
        archivo = self._ruta(ruta)
        atributos = archivo.stat()
        if atributos.st_nlink > 1:
            raise ValueError("No se permiten archivos con enlaces físicos múltiples.")
        if atributos.st_size > maximo:
            raise ArchivoNoTexto("El archivo supera el límite de tamaño.")
        with archivo.open("rb") as entrada:
            contenido = entrada.read(maximo + 1)
        if len(contenido) > maximo:
            raise ArchivoNoTexto("El archivo supera el límite de tamaño.")
        return archivo, contenido

    def _leer(self, ruta):
        archivo, contenido = self._leer_bytes(ruta, MAX_ARCHIVO)
        if b"\0" in contenido:
            raise ArchivoNoTexto("El archivo es binario.")
        try:
            return archivo, contenido, contenido.decode("utf-8")
        except UnicodeDecodeError as error:
            raise ArchivoNoTexto("El archivo no está codificado en UTF-8.") from error

    def listar_archivos(self, directorio="."):
        archivos = []
        largo = 0
        for ruta in self._archivos(directorio):
            if ruta is None or len(archivos) >= MAX_RESULTADOS or largo + len(ruta) > MAX_SALIDA:
                return {"archivos": archivos, "truncado": True}
            archivos.append(ruta)
            largo += len(ruta)
        return {"archivos": archivos, "truncado": False}

    def buscar_texto(self, texto, directorio="."):
        if not isinstance(texto, str) or not texto or len(texto) > 500 or "\n" in texto:
            raise ValueError("El texto debe tener entre 1 y 500 caracteres y no contener saltos de línea.")
        coincidencias = []
        largo = 0
        bytes_leidos = 0
        for ruta in self._archivos(directorio):
            if ruta is None:
                return {"coincidencias": coincidencias, "truncado": True}
            try:
                _, original, contenido = self._leer(ruta)
            except ArchivoNoTexto:
                continue
            bytes_leidos += len(original)
            if bytes_leidos > MAX_BUSQUEDA:
                return {"coincidencias": coincidencias, "truncado": True}
            for numero, linea in enumerate(contenido.splitlines(), 1):
                if texto.casefold() not in linea.casefold():
                    continue
                fragmento = linea[:500]
                if len(coincidencias) >= MAX_RESULTADOS or largo + len(fragmento) + len(ruta) > MAX_SALIDA:
                    return {"coincidencias": coincidencias, "truncado": True}
                coincidencias.append({"ruta": ruta, "linea": numero, "texto": fragmento})
                largo += len(fragmento) + len(ruta)
        return {"coincidencias": coincidencias, "truncado": False}

    def leer_archivo(self, ruta, inicio=None, fin=None, pagina=None, desplazamiento=None):
        if isinstance(ruta, str) and Path(ruta).suffix.lower() == ".pdf":
            return self._leer_pdf(ruta, 1 if pagina is None else pagina,
                                  0 if desplazamiento is None else desplazamiento, inicio, fin)
        if pagina is not None or desplazamiento is not None:
            raise ValueError("pagina y desplazamiento solo se aplican a PDF.")
        inicio = 1 if inicio is None else inicio
        fin = inicio + 99 if fin is None else fin
        if type(inicio) is not int or type(fin) is not int or inicio < 1 or fin < inicio or fin - inicio >= 200:
            raise ValueError("Solicita entre 1 y 200 líneas, con inicio y fin válidos.")
        _, _, contenido = self._leer(ruta)
        lineas = contenido.splitlines()
        if inicio > len(lineas):
            raise ValueError("La línea inicial no existe.")
        seleccion = "\n".join(lineas[inicio - 1:fin])
        truncado = len(seleccion) > MAX_SALIDA
        contenido_devuelto = seleccion[:MAX_SALIDA]
        fin_devuelto = inicio + len(contenido_devuelto.splitlines()) - 1 if truncado else min(fin, len(lineas))
        return {"ruta": ruta, "inicio": inicio, "fin": fin_devuelto,
                "contenido": contenido_devuelto, "truncado": truncado}

    def _leer_pdf(self, ruta, pagina, desplazamiento, inicio=None, fin=None):
        if type(pagina) is not int or pagina < 1 or type(desplazamiento) is not int or desplazamiento < 0:
            raise ValueError("La página debe ser positiva y el desplazamiento no negativo.")
        rango = inicio is not None or fin is not None
        if rango:
            inicio = 1 if inicio is None else inicio
            fin = inicio + 99 if fin is None else fin
            if type(inicio) is not int or type(fin) is not int or inicio < 1 or fin < inicio or fin - inicio >= 200:
                raise ValueError("Solicita entre 1 y 200 líneas, con inicio y fin válidos.")
        _, contenido = self._leer_bytes(ruta, MAX_PDF)
        try:
            documento = PdfReader(io.BytesIO(contenido))
            if documento.is_encrypted:
                raise ValueError("El PDF está cifrado; no se admiten contraseñas.")
            total = len(documento.pages)
            if pagina > total:
                raise ValueError(f"El PDF tiene {total} páginas.")
            texto = documento.pages[pagina - 1].extract_text()
        except PdfReadError as error:
            raise ValueError(f"No se pudo leer el PDF: {error}") from error
        if not texto.strip():
            return {"ruta": ruta, "pagina": pagina, "total_paginas": total, "contenido": "",
                    "siguiente_pagina": pagina + 1 if pagina < total else None,
                    "aviso": "Esta página no contiene texto extraíble; puede requerir OCR."}
        datos_rango = {}
        lineas = texto.splitlines()
        if rango:
            if inicio > len(lineas):
                siguiente = f" Para continuar, usa pagina={pagina + 1} e inicio=1." if pagina < total else " Es la última página."
                raise ValueError(f"La página {pagina} tiene {len(lineas)} línea(s).{siguiente}")
            texto = "\n".join(lineas[inicio - 1:fin])
            datos_rango = {"inicio": inicio, "fin": min(fin, len(lineas))}
        if desplazamiento >= len(texto):
            raise ValueError("El desplazamiento supera el texto de la página.")
        hasta = min(desplazamiento + MAX_SALIDA, len(texto))
        return {"ruta": ruta, "pagina": pagina, "total_paginas": total, "total_lineas_pagina": len(lineas),
                "siguiente_pagina": pagina + 1 if pagina < total else None, **datos_rango,
                "contenido": texto[desplazamiento:hasta], "truncado": hasta < len(texto),
                "siguiente_desplazamiento": hasta if hasta < len(texto) else None}

    def editar_archivo(self, ruta, antes, despues, confirmar):
        if not isinstance(antes, str) or not antes or len(antes) > 8000:
            raise ValueError("El texto anterior debe tener entre 1 y 8000 caracteres.")
        if not isinstance(despues, str) or len(despues) > 12000:
            raise ValueError("El texto nuevo debe tener como máximo 12000 caracteres.")
        archivo, original, contenido = self._leer(ruta)
        if "\r\n" in contenido and "\n" not in contenido.replace("\r\n", ""):
            antes = antes.replace("\r\n", "\n").replace("\n", "\r\n")
            despues = despues.replace("\r\n", "\n").replace("\n", "\r\n")
        if contenido.count(antes) != 1:
            raise ValueError("El texto anterior debe aparecer exactamente una vez.")
        nuevo = contenido.replace(antes, despues, 1)
        if nuevo == contenido:
            raise ValueError("La edición no modifica el archivo.")
        nuevo_bytes = nuevo.encode("utf-8")
        if len(nuevo_bytes) > MAX_ARCHIVO:
            raise ValueError("El archivo editado supera el límite de tamaño.")
        diff = "".join(difflib.unified_diff(
            contenido.splitlines(keepends=True), nuevo.splitlines(keepends=True),
            fromfile=ruta, tofile=ruta,
        ))
        if len(diff) > MAX_SALIDA:
            raise ValueError("La diferencia supera el límite de presentación.")
        if not confirmar(ruta, diff):
            return {"ruta": ruta, "editado": False, "mensaje": "Edición rechazada por el usuario."}
        if self._leer(ruta)[1] != original:
            raise ValueError("El archivo cambió durante la confirmación; vuelve a leerlo.")
        temporal = None
        try:
            with tempfile.NamedTemporaryFile(dir=archivo.parent, prefix=".chat-edit-", delete=False) as salida:
                temporal = Path(salida.name)
                salida.write(nuevo_bytes)
            os.chmod(temporal, stat.S_IMODE(archivo.stat().st_mode))
            if self._leer(ruta)[1] != original:
                raise ValueError("El archivo cambió durante la edición; vuelve a leerlo.")
            os.replace(temporal, archivo)
            temporal = None
        finally:
            if temporal is not None:
                temporal.unlink(missing_ok=True)
        return {"ruta": ruta, "editado": True}
