"""Preparación y aplicación de cambios aprobados en archivos del workspace."""
import difflib
import hashlib
import os
import stat
import unicodedata
import uuid
from contextlib import contextmanager
from pathlib import PurePosixPath, PureWindowsPath

from app.nucleo.ruta_portable import RutaPortable
from app.servicios import skills

MAX_BYTES = 128 * 1024
EXCLUIDOS = frozenset({".git", ".venv", ".venv-linux", "venv", "node_modules", "__pycache__"})


class ErrorEdicion(Exception):
    def __init__(self, mensaje, estado=400):
        super().__init__(mensaje)
        self.estado = estado


def _ruta(ruta):
    if not isinstance(ruta, str) or not ruta.strip() or "\0" in ruta or len(ruta) > 1024:
        raise ErrorEdicion("La ruta debe ser texto relativo no vacío.")
    normalizada = RutaPortable.normalizar(ruta)
    partes = PurePosixPath(normalizada).parts
    windows = PureWindowsPath(ruta)
    if (
        not partes or PurePosixPath(normalizada).is_absolute() or windows.is_absolute()
        or windows.drive or ".." in partes or any(parte.casefold() in EXCLUIDOS for parte in partes)
    ):
        raise ErrorEdicion("La ruta debe estar dentro del workspace y fuera de directorios excluidos.", 403)
    if os.name == "nt":
        from app.servicios.edicion_windows import validar_partes
        validar_partes(partes)
    return partes


@contextmanager
def _directorio(workspace_id, ruta, raiz_esperada=None):
    if os.name not in ("posix", "nt") or (
        os.name == "posix" and (not hasattr(os, "O_NOFOLLOW") or os.open not in os.supports_dir_fd)
    ):
        raise ErrorEdicion("La edición segura no está disponible en este servidor.", 501)
    try:
        skills.preparar(["archivos"])
        workspace = skills.resolver_workspace(workspace_id)
    except skills.ErrorSkill as fallo:
        raise ErrorEdicion(str(fallo), fallo.estado) from fallo
    partes = _ruta(ruta)
    if os.name == "nt":
        from app.servicios.edicion_windows import directorio
        with directorio(workspace.ruta, partes, raiz_esperada) as resultado:
            yield resultado
        return
    abiertos = []
    try:
        fd = os.open(workspace.ruta, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        abiertos.append(fd)
        raiz = os.fstat(fd)
        identidad = [raiz.st_dev, raiz.st_ino]
        if raiz_esperada is not None and identidad != raiz_esperada:
            raise ErrorEdicion("El workspace cambió desde la propuesta; no se aplicó el cambio.", 409)
        for parte in partes[:-1]:
            fd = os.open(parte, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            abiertos.append(fd)
        yield fd, partes[-1], identidad
    except OSError as fallo:
        raise ErrorEdicion("No se pudo acceder a la ruta; comprueba que exista y no contenga enlaces.", 409) from fallo
    finally:
        for fd in reversed(abiertos):
            os.close(fd)


def _leer(fd, nombre):
    if os.name == "nt":
        from app.servicios.edicion_windows import leer
        return leer(fd, nombre)
    try:
        archivo = os.open(nombre, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    except FileNotFoundError:
        return None, None
    try:
        info = os.fstat(archivo)
        if not stat.S_ISREG(info.st_mode):
            raise ErrorEdicion("Solo se pueden editar archivos regulares.", 403)
        with os.fdopen(archivo, "rb") as entrada:
            archivo = None
            datos = entrada.read(MAX_BYTES + 1)
        if len(datos) > MAX_BYTES or b"\0" in datos:
            raise ErrorEdicion("El archivo debe ser texto de hasta 128 KiB.", 413)
        try:
            return datos.decode("utf-8"), info
        except UnicodeDecodeError as fallo:
            raise ErrorEdicion("El archivo debe estar codificado en UTF-8.", 415) from fallo
    finally:
        if archivo is not None:
            os.close(archivo)


def _texto(valor, nombre):
    if not isinstance(valor, str) or "\0" in valor:
        raise ErrorEdicion(f"{nombre} debe ser texto UTF-8 sin caracteres NUL.")
    try:
        datos = valor.encode("utf-8")
    except UnicodeEncodeError as fallo:
        raise ErrorEdicion(f"{nombre} no es UTF-8 válido.") from fallo
    if len(datos) > MAX_BYTES:
        raise ErrorEdicion(f"{nombre} supera 128 KiB.", 413)
    return valor


def _hash(texto):
    return hashlib.sha256(texto.encode("utf-8")).hexdigest()


def _vista(anterior, nuevo, ruta):
    lineas = difflib.unified_diff(
        (anterior or "").splitlines(keepends=True), nuevo.splitlines(keepends=True),
        fromfile="/dev/null" if anterior is None else "antes/" + ruta,
        tofile="despues/" + ruta,
    )
    resultado = []
    for linea in lineas:
        linea = "".join(
            f"\\u{ord(caracter):04x}"
            if unicodedata.category(caracter).startswith("C") and caracter not in "\n\t"
            else caracter
            for caracter in linea
        )
        if not linea.endswith("\n"):
            linea += "\n\\ Sin salto de línea al final\n"
        resultado.append(linea)
    return "".join(resultado)


def preparar(workspace_id, nombre, argumentos):
    if not isinstance(argumentos, dict):
        raise ErrorEdicion("Argumentos de edición inválidos.")
    if nombre == "archivos_crear":
        if set(argumentos) != {"ruta", "contenido"}:
            raise ErrorEdicion("La creación requiere ruta y contenido.")
    elif nombre == "archivos_editar":
        if set(argumentos) != {"ruta", "texto_antiguo", "texto_nuevo"}:
            raise ErrorEdicion("La edición requiere ruta, texto_antiguo y texto_nuevo.")
    else:
        raise ErrorEdicion("Herramienta de escritura desconocida.")
    ruta = argumentos["ruta"]
    with _directorio(workspace_id, ruta) as (fd, archivo, raiz):
        anterior, info = _leer(fd, archivo)
        if nombre == "archivos_crear":
            if anterior is not None:
                raise ErrorEdicion("El archivo ya existe; no se sobrescribirá.", 409)
            nuevo = _texto(argumentos["contenido"], "contenido")
        else:
            if anterior is None:
                raise ErrorEdicion("El archivo que se desea editar no existe.", 404)
            antiguo = _texto(argumentos["texto_antiguo"], "texto_antiguo")
            reemplazo = _texto(argumentos["texto_nuevo"], "texto_nuevo")
            if not antiguo or anterior.count(antiguo) != 1:
                raise ErrorEdicion("texto_antiguo debe coincidir exactamente una vez.", 409)
            nuevo = _texto(anterior.replace(antiguo, reemplazo, 1), "resultado")
            if nuevo == anterior:
                raise ErrorEdicion("La edición no produce cambios.")
        return {
            "id": uuid.uuid4().hex, "operacion": "crear" if anterior is None else "editar",
            "ruta": ruta, "diff": _vista(anterior, nuevo, ruta), "contenido_nuevo": nuevo,
            "hash_anterior": None if anterior is None else _hash(anterior),
            "identidad_anterior": None if info is None else [info.st_dev, info.st_ino, info.st_mode],
            "workspace_raiz": raiz,
            "directorio": _identidad_directorio(fd),
        }


def _identidad_directorio(fd):
    if os.name == "nt":
        fd = fd.fd
    info = os.fstat(fd)
    return [info.st_dev, info.st_ino]


def aplicar(workspace_id, propuesta):
    ruta = propuesta["ruta"]
    with _directorio(workspace_id, ruta, propuesta["workspace_raiz"]) as (fd, nombre, _):
        if os.name == "nt":
            from app.servicios.edicion_windows import aplicar as aplicar_windows
            aplicar_windows(fd, nombre, propuesta)
            return
        import fcntl

        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as fallo:
            raise ErrorEdicion("Otra edición está usando esta carpeta; no se aplicó el cambio.", 409) from fallo
        carpeta = os.fstat(fd)
        if [carpeta.st_dev, carpeta.st_ino] != propuesta["directorio"]:
            raise ErrorEdicion("La carpeta cambió desde la vista previa; no se aplicó el cambio.", 409)
        actual, info = _leer(fd, nombre)
        identidad = None if info is None else [info.st_dev, info.st_ino, info.st_mode]
        if identidad != propuesta["identidad_anterior"] or (
            actual is not None and _hash(actual) != propuesta["hash_anterior"]
        ):
            raise ErrorEdicion("El archivo cambió desde la vista previa; no se aplicó el cambio.", 409)
        temporal = ".agente-" + uuid.uuid4().hex + ".tmp"
        creado = False
        try:
            modo = stat.S_IMODE(info.st_mode) if info is not None else 0o666
            archivo = os.open(
                temporal, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, modo, dir_fd=fd,
            )
            creado = True
            with os.fdopen(archivo, "wb") as salida:
                if info is not None:
                    os.fchmod(salida.fileno(), modo)
                salida.write(propuesta["contenido_nuevo"].encode("utf-8"))
                salida.flush()
                os.fsync(salida.fileno())
            actual, nueva_info = _leer(fd, nombre)
            nueva_identidad = None if nueva_info is None else [nueva_info.st_dev, nueva_info.st_ino, nueva_info.st_mode]
            if nueva_identidad != identidad or (
                actual is not None and _hash(actual) != propuesta["hash_anterior"]
            ):
                raise ErrorEdicion("El archivo cambió durante la aprobación; no se aplicó el cambio.", 409)
            if info is None:
                os.link(temporal, nombre, src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
                os.unlink(temporal, dir_fd=fd)
            else:
                os.replace(temporal, nombre, src_dir_fd=fd, dst_dir_fd=fd)
            creado = False
        finally:
            if creado:
                os.unlink(temporal, dir_fd=fd)
