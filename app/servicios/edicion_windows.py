"""Operaciones de edición con handles y protección de rutas en Windows."""
import ctypes
import hashlib
import msvcrt
import os
import re
import stat
import uuid
from contextlib import contextmanager
from ctypes import wintypes
from pathlib import Path

from app.servicios.edicion_archivos import ErrorEdicion, MAX_BYTES, _hash, _identidad_directorio


_kernel = ctypes.WinDLL("kernel32", use_last_error=True)
_advapi = ctypes.WinDLL("advapi32", use_last_error=True)
_kernel.CreateFileW.argtypes = [
    wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
    wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
]
_kernel.CreateFileW.restype = wintypes.HANDLE
_kernel.GetFinalPathNameByHandleW.argtypes = [wintypes.HANDLE, wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD]
_kernel.GetFinalPathNameByHandleW.restype = wintypes.DWORD
_kernel.SetFileInformationByHandle.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
_kernel.SetFileInformationByHandle.restype = wintypes.BOOL
_kernel.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
_kernel.CreateMutexW.restype = wintypes.HANDLE
_kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
_kernel.WaitForSingleObject.restype = wintypes.DWORD
_kernel.ReleaseMutex.argtypes = [wintypes.HANDLE]
_kernel.ReleaseMutex.restype = wintypes.BOOL
_kernel.CloseHandle.argtypes = [wintypes.HANDLE]
_kernel.CloseHandle.restype = wintypes.BOOL
_advapi.GetKernelObjectSecurity.argtypes = [
    wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
]
_advapi.GetKernelObjectSecurity.restype = wintypes.BOOL
_advapi.SetKernelObjectSecurity.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p]
_advapi.SetKernelObjectSecurity.restype = wintypes.BOOL

_INVALID_HANDLE = ctypes.c_void_p(-1).value
_REPARSE = 0x400
_BACKUP_SEMANTICS = 0x02000000
_OPEN_REPARSE_POINT = 0x00200000
_LIST_DIRECTORY = 0x00000001
_READ_ATTRIBUTES = 0x00000080
_SHARE_READ = 0x00000001
_SHARE_WRITE = 0x00000002
_CREATE_NEW = 1
_OPEN_EXISTING = 3
_FILE_RENAME_INFO = 3
_FILE_DISPOSITION_INFO = 4
_READ = 0x80000000
_WRITE = 0x40000000
_DELETE = 0x00010000
_READ_CONTROL = 0x00020000
_WRITE_DAC = 0x00040000
_WRITE_OWNER = 0x00080000
_SECURITY = 0x00000007
_RESERVADO = re.compile(
    r"^(CON|CONIN\$|CONOUT\$|PRN|AUX|NUL|CLOCK\$|COM[1-9¹²³]|LPT[1-9¹²³])$",
    re.IGNORECASE,
)


def validar_partes(partes):
    for parte in partes:
        try:
            parte.encode("utf-16-le")
        except UnicodeEncodeError as fallo:
            raise ErrorEdicion("La ruta contiene caracteres inválidos en Windows.", 400) from fallo
        if (
            parte[-1] in ". " or _RESERVADO.fullmatch(parte.partition(".")[0].rstrip(" "))
            or any(ord(c) < 32 or c in '<>:"|?*' for c in parte)
        ):
            raise ErrorEdicion("La ruta contiene un nombre no permitido en Windows.", 403)


def _abrir(ruta, acceso, compartir, disposicion, directorio=False):
    flags = _OPEN_REPARSE_POINT | (_BACKUP_SEMANTICS if directorio else 0)
    handle = _kernel.CreateFileW(str(ruta), acceso, compartir, None, disposicion, flags, None)
    if handle == _INVALID_HANDLE:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        modo = os.O_WRONLY if acceso & _WRITE else os.O_RDONLY
        return msvcrt.open_osfhandle(handle, modo | os.O_BINARY)
    except OSError:
        _kernel.CloseHandle(handle)
        raise


def _comprobar(fd, nombre, es_directorio):
    info = os.fstat(fd)
    if (
        info.st_file_attributes & _REPARSE or not info.st_ino
        or (es_directorio and not stat.S_ISDIR(info.st_mode))
        or (not es_directorio and not stat.S_ISREG(info.st_mode))
    ):
        raise ErrorEdicion("La ruta contiene un enlace o no es un archivo o carpeta regular.", 403)
    handle = msvcrt.get_osfhandle(fd)
    longitud = _kernel.GetFinalPathNameByHandleW(handle, None, 0, 0)
    if not longitud:
        raise ctypes.WinError(ctypes.get_last_error())
    buffer = ctypes.create_unicode_buffer(longitud + 1)
    if not _kernel.GetFinalPathNameByHandleW(handle, buffer, len(buffer), 0):
        raise ctypes.WinError(ctypes.get_last_error())
    if nombre and Path(buffer.value).name.casefold() != nombre.casefold():
        raise ErrorEdicion("La ruta usa un alias de nombre no permitido.", 403)
    return info


class Directorio:
    def __init__(self, ruta, fd):
        self.ruta = ruta
        self.fd = fd


@contextmanager
def directorio(raiz, partes, raiz_esperada):
    abiertos = []
    try:
        raiz = Path(raiz)
        ruta = Path(raiz.anchor)
        fd = _abrir(ruta, _LIST_DIRECTORY | _READ_ATTRIBUTES, _SHARE_READ | _SHARE_WRITE, _OPEN_EXISTING, True)
        abiertos.append(fd)
        _comprobar(fd, None, True)
        for parte in raiz.parts[1:]:
            ruta = ruta / parte
            fd = _abrir(ruta, _LIST_DIRECTORY | _READ_ATTRIBUTES, _SHARE_READ | _SHARE_WRITE, _OPEN_EXISTING, True)
            abiertos.append(fd)
            _comprobar(fd, parte, True)
        info = os.fstat(fd)
        identidad = [info.st_dev, info.st_ino]
        if raiz_esperada is not None and identidad != raiz_esperada:
            raise ErrorEdicion("El workspace cambió desde la propuesta; no se aplicó el cambio.", 409)
        for parte in partes[:-1]:
            ruta = ruta / parte
            fd = _abrir(ruta, _LIST_DIRECTORY | _READ_ATTRIBUTES, _SHARE_READ | _SHARE_WRITE, _OPEN_EXISTING, True)
            abiertos.append(fd)
            _comprobar(fd, parte, True)
        yield Directorio(ruta, fd), partes[-1], identidad
    except OSError as fallo:
        raise ErrorEdicion(
            "No se pudo operar de forma segura en Windows; revisa los permisos y el sistema de archivos.", 409,
        ) from fallo
    finally:
        for fd in reversed(abiertos):
            os.close(fd)


def leer(directorio, nombre):
    try:
        fd = _abrir(directorio.ruta / nombre, _READ | _READ_CONTROL, _SHARE_READ, _OPEN_EXISTING)
    except FileNotFoundError:
        return None, None
    try:
        info = _comprobar(fd, nombre, False)
        with os.fdopen(fd, "rb") as entrada:
            fd = None
            datos = entrada.read(MAX_BYTES + 1)
        if len(datos) > MAX_BYTES or b"\0" in datos:
            raise ErrorEdicion("El archivo debe ser texto de hasta 128 KiB.", 413)
        try:
            return datos.decode("utf-8"), info
        except UnicodeDecodeError as fallo:
            raise ErrorEdicion("El archivo debe estar codificado en UTF-8.", 415) from fallo
    finally:
        if fd is not None:
            os.close(fd)


@contextmanager
def _bloqueo(directorio):
    identidad = repr(_identidad_directorio(directorio)).encode("ascii")
    nombre = "Global\\servidor-agente-local-" + hashlib.sha256(identidad).hexdigest()
    mutex = _kernel.CreateMutexW(None, False, nombre)
    if not mutex:
        raise ctypes.WinError(ctypes.get_last_error())
    adquirido = False
    try:
        estado = _kernel.WaitForSingleObject(mutex, 0)
        if estado == 0x102:
            raise ErrorEdicion("Otra edición está usando esta carpeta; no se aplicó el cambio.", 409)
        if estado not in (0, 0x80):
            raise ctypes.WinError(ctypes.get_last_error())
        adquirido = True
        yield
    finally:
        if adquirido:
            _kernel.ReleaseMutex(mutex)
        _kernel.CloseHandle(mutex)


def _copiar_seguridad(origen, destino):
    largo = wintypes.DWORD()
    _advapi.GetKernelObjectSecurity(origen, _SECURITY, None, 0, ctypes.byref(largo))
    if not largo.value:
        raise ctypes.WinError(ctypes.get_last_error())
    descriptor = ctypes.create_string_buffer(largo.value)
    if not _advapi.GetKernelObjectSecurity(origen, _SECURITY, descriptor, largo, ctypes.byref(largo)):
        raise ctypes.WinError(ctypes.get_last_error())
    if not _advapi.SetKernelObjectSecurity(destino, _SECURITY, descriptor):
        raise ctypes.WinError(ctypes.get_last_error())


def _renombrar(fd, directorio, nombre, reemplazar):
    destino = str(directorio.ruta / nombre)
    longitud = len(destino.encode("utf-16-le"))

    class Renombrar(ctypes.Structure):
        _fields_ = [
            ("reemplazar", ctypes.c_ubyte), ("directorio", wintypes.HANDLE),
            ("longitud", wintypes.DWORD), ("nombre", ctypes.c_wchar * (longitud // 2 + 1)),
        ]
    datos = Renombrar(reemplazar, None, longitud, destino)
    if not _kernel.SetFileInformationByHandle(
        msvcrt.get_osfhandle(fd), _FILE_RENAME_INFO, ctypes.byref(datos), ctypes.sizeof(datos),
    ):
        raise ctypes.WinError(ctypes.get_last_error())


def aplicar(directorio, nombre, propuesta):
    with _bloqueo(directorio):
        if _identidad_directorio(directorio) != propuesta["directorio"]:
            raise ErrorEdicion("La carpeta cambió desde la vista previa; no se aplicó el cambio.", 409)
        actual, info = leer(directorio, nombre)
        identidad = None if info is None else [info.st_dev, info.st_ino, info.st_mode]
        if identidad != propuesta["identidad_anterior"] or (
            actual is not None and _hash(actual) != propuesta["hash_anterior"]
        ):
            raise ErrorEdicion("El archivo cambió desde la vista previa; no se aplicó el cambio.", 409)
        temporal = ".agente-" + uuid.uuid4().hex + ".tmp"
        fd = _abrir(
            directorio.ruta / temporal, _WRITE | _DELETE | _WRITE_DAC | _WRITE_OWNER, 0, _CREATE_NEW,
        )
        renombrado = False
        try:
            if info is not None:
                origen = _abrir(directorio.ruta / nombre, _READ | _READ_CONTROL, _SHARE_READ, _OPEN_EXISTING)
                try:
                    anterior = _comprobar(origen, nombre, False)
                    if [anterior.st_dev, anterior.st_ino, anterior.st_mode] != identidad:
                        raise ErrorEdicion("El archivo cambió durante la aprobación.", 409)
                    _copiar_seguridad(msvcrt.get_osfhandle(origen), msvcrt.get_osfhandle(fd))
                finally:
                    os.close(origen)
            datos = propuesta["contenido_nuevo"].encode("utf-8")
            with os.fdopen(os.dup(fd), "wb") as salida:
                salida.write(datos)
                salida.flush()
                os.fsync(salida.fileno())
            actual, nueva_info = leer(directorio, nombre)
            nueva_identidad = None if nueva_info is None else [
                nueva_info.st_dev, nueva_info.st_ino, nueva_info.st_mode,
            ]
            if nueva_identidad != identidad or (
                actual is not None and _hash(actual) != propuesta["hash_anterior"]
            ):
                raise ErrorEdicion("El archivo cambió durante la aprobación; no se aplicó el cambio.", 409)
            _renombrar(fd, directorio, nombre, info is not None)
            renombrado = True
        finally:
            if not renombrado:
                borrar = wintypes.BOOLEAN(True)
                if not _kernel.SetFileInformationByHandle(
                    msvcrt.get_osfhandle(fd), _FILE_DISPOSITION_INFO, ctypes.byref(borrar), ctypes.sizeof(borrar),
                ):
                    fallo = ctypes.get_last_error()
                    os.close(fd)
                    raise ctypes.WinError(fallo)
            os.close(fd)
