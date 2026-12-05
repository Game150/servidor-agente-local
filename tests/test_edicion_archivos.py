import os
import subprocess
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app.servicios import edicion_archivos as edicion


@unittest.skipUnless(
    os.name == "nt" or (os.name == "posix" and hasattr(os, "O_NOFOLLOW")),
    "Requiere Windows o POSIX con O_NOFOLLOW",
)
class EdicionArchivosTests(unittest.TestCase):
    def setUp(self):
        self.temporal = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporal.cleanup)
        self.raiz = Path(self.temporal.name) / "workspace"
        self.raiz.mkdir()
        self.preparar_skill = patch("app.servicios.edicion_archivos.skills.preparar")
        self.resolver = patch(
            "app.servicios.edicion_archivos.skills.resolver_workspace",
            return_value=SimpleNamespace(ruta=self.raiz),
        )
        self.preparar_skill.start()
        self.resolver.start()
        self.addCleanup(self.preparar_skill.stop)
        self.addCleanup(self.resolver.stop)

    def test_crear_y_editar_solo_al_aplicar_preservando_modo(self):
        propuesta = edicion.preparar("w", "archivos_crear", {"ruta": "a.txt", "contenido": "hola\n"})
        archivo = self.raiz / "a.txt"
        self.assertFalse(archivo.exists())
        self.assertIn("+hola", propuesta["diff"])
        edicion.aplicar("w", propuesta)
        self.assertEqual(archivo.read_text(encoding="utf-8"), "hola\n")
        if os.name == "posix":
            archivo.chmod(0o640)
        propuesta = edicion.preparar("w", "archivos_editar", {
            "ruta": "a.txt", "texto_antiguo": "hola", "texto_nuevo": "adiós",
        })
        self.assertEqual(archivo.read_text(encoding="utf-8"), "hola\n")
        edicion.aplicar("w", propuesta)
        self.assertEqual(archivo.read_text(encoding="utf-8"), "adiós\n")
        if os.name == "posix":
            self.assertEqual(archivo.stat().st_mode & 0o777, 0o640)

    def test_cambios_externos_y_creacion_con_colision_se_rechazan(self):
        archivo = self.raiz / "a.txt"
        archivo.write_text("antes", encoding="utf-8")
        propuesta = edicion.preparar("w", "archivos_editar", {
            "ruta": "a.txt", "texto_antiguo": "antes", "texto_nuevo": "nuevo",
        })
        archivo.write_text("otro", encoding="utf-8")
        with self.assertRaises(edicion.ErrorEdicion):
            edicion.aplicar("w", propuesta)
        self.assertEqual(archivo.read_text(encoding="utf-8"), "otro")
        propuesta = edicion.preparar("w", "archivos_crear", {"ruta": "b.txt", "contenido": "modelo"})
        (self.raiz / "b.txt").write_text("externo", encoding="utf-8")
        with self.assertRaises(edicion.ErrorEdicion):
            edicion.aplicar("w", propuesta)
        self.assertEqual((self.raiz / "b.txt").read_text(encoding="utf-8"), "externo")

    def test_escapes_enlaces_y_reemplazo_ambiguo_se_rechazan(self):
        (self.raiz / "a.txt").write_text("a a", encoding="utf-8")
        externo = Path(self.temporal.name) / "externo"
        externo.mkdir()
        for ruta in ("../externo/x", ".git/config"):
            with self.subTest(ruta=ruta), self.assertRaises(edicion.ErrorEdicion):
                edicion.preparar("w", "archivos_crear", {"ruta": ruta, "contenido": "x"})
        with self.assertRaises(edicion.ErrorEdicion):
            edicion.preparar("w", "archivos_editar", {
                "ruta": "a.txt", "texto_antiguo": "a", "texto_nuevo": "b",
            })

    def test_sustitucion_de_carpeta_entre_propuesta_y_aprobacion_se_rechaza(self):
        carpeta = self.raiz / "carpeta"
        carpeta.mkdir()
        propuesta = edicion.preparar("w", "archivos_crear", {"ruta": "carpeta/a.txt", "contenido": "hola"})
        carpeta.rename(self.raiz / "anterior")
        carpeta.mkdir()
        with self.assertRaises(edicion.ErrorEdicion):
            edicion.aplicar("w", propuesta)
        self.assertFalse((carpeta / "a.txt").exists())

    def test_enlace_de_carpeta_se_rechaza(self):
        externo = Path(self.temporal.name) / "externo"
        externo.mkdir()
        try:
            (self.raiz / "enlace").symlink_to(externo, target_is_directory=True)
        except OSError as fallo:
            if os.name == "nt" and fallo.winerror == 1314:
                self.skipTest("Crear enlaces simbólicos requiere privilegios en Windows.")
            raise
        with self.assertRaises(edicion.ErrorEdicion):
            edicion.preparar("w", "archivos_crear", {"ruta": "enlace/x", "contenido": "x"})

    def test_sustitucion_por_enlace_entre_propuesta_y_aprobacion_se_rechaza(self):
        archivo = self.raiz / "a.txt"
        externo = Path(self.temporal.name) / "otro.txt"
        archivo.write_text("original", encoding="utf-8")
        externo.write_text("fuera", encoding="utf-8")
        propuesta = edicion.preparar("w", "archivos_editar", {
            "ruta": "a.txt", "texto_antiguo": "original", "texto_nuevo": "cambio",
        })
        archivo.unlink()
        try:
            archivo.symlink_to(externo)
        except OSError as fallo:
            if os.name == "nt" and fallo.winerror == 1314:
                self.skipTest("Crear enlaces simbólicos requiere privilegios en Windows.")
            raise
        with self.assertRaises(edicion.ErrorEdicion):
            edicion.aplicar("w", propuesta)
        self.assertEqual(externo.read_text(encoding="utf-8"), "fuera")

    def test_vista_identifica_controles_y_ausencia_de_salto(self):
        vista = edicion._vista("antes\n", "a\x1b[2J", "texto")
        self.assertIn("\\u001b[2J", vista)
        self.assertIn("Sin salto de línea", vista)

    @unittest.skipIf(os.name == "nt", "fcntl solo está disponible en POSIX")
    def test_ediciones_concurrentes_en_carpeta_se_rechazan(self):
        import fcntl

        propuesta = edicion.preparar("w", "archivos_crear", {"ruta": "a.txt", "contenido": "hola"})
        fd = os.open(self.raiz, os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            with self.assertRaisesRegex(edicion.ErrorEdicion, "Otra edición"):
                edicion.aplicar("w", propuesta)
        finally:
            os.close(fd)
        self.assertFalse((self.raiz / "a.txt").exists())

    @unittest.skipUnless(os.name == "nt", "Requiere Windows")
    def test_windows_rechaza_junction_y_nombres_especiales(self):
        externo = Path(self.temporal.name) / "externo"
        externo.mkdir()
        enlace = self.raiz / "enlace"
        subprocess.run(
            [os.environ["COMSPEC"], "/c", "mklink", "/J", str(enlace), str(externo)],
            check=True, capture_output=True,
        )
        self.addCleanup(lambda: enlace.rmdir())
        for ruta in (
            "enlace/x", "archivo.txt:flujo", "CON.txt", "CONIN$", "archivo. ", ".GIT/config", "\ud800.txt",
        ):
            with self.subTest(ruta=ruta), self.assertRaises(edicion.ErrorEdicion):
                edicion.preparar("w", "archivos_crear", {"ruta": ruta, "contenido": "x"})
        self.assertEqual(list(externo.iterdir()), [])

    @unittest.skipUnless(os.name == "nt", "Requiere Windows")
    def test_windows_protege_carpetas_y_bloquea_ediciones_concurrentes(self):
        from app.servicios import edicion_windows

        propuesta = edicion.preparar("w", "archivos_crear", {"ruta": "a.txt", "contenido": "hola"})
        with edicion._directorio("w", "a.txt") as (directorio, _, _):
            with self.assertRaises(OSError):
                self.raiz.rename(self.raiz.with_name("workspace-otro"))
            with edicion_windows._bloqueo(directorio), ThreadPoolExecutor(max_workers=1) as ejecutor:
                futuro = ejecutor.submit(edicion.aplicar, "w", propuesta)
                with self.assertRaisesRegex(edicion.ErrorEdicion, "Otra edición"):
                    futuro.result()
        self.assertFalse((self.raiz / "a.txt").exists())

    @unittest.skipUnless(os.name == "nt", "Requiere Windows")
    def test_windows_rechaza_si_no_puede_conservar_seguridad(self):
        archivo = self.raiz / "😀.txt"
        archivo.write_text("antes", encoding="utf-8")
        propuesta = edicion.preparar("w", "archivos_editar", {
            "ruta": archivo.name, "texto_antiguo": "antes", "texto_nuevo": "después",
        })
        with patch("app.servicios.edicion_windows._copiar_seguridad", side_effect=OSError("ACL")):
            with self.assertRaises(edicion.ErrorEdicion):
                edicion.aplicar("w", propuesta)
        self.assertEqual(archivo.read_text(encoding="utf-8"), "antes")
        self.assertEqual([p.name for p in self.raiz.iterdir()], [archivo.name])
        edicion.aplicar("w", propuesta)
        self.assertEqual(archivo.read_text(encoding="utf-8"), "después")

    @unittest.skipUnless(os.name == "nt", "Requiere Windows")
    def test_windows_conserva_descriptor_de_seguridad(self):
        import ctypes
        import msvcrt
        from ctypes import wintypes
        from app.servicios import edicion_windows

        def descriptor(ruta):
            fd = edicion_windows._abrir(ruta, edicion_windows._READ_CONTROL, 7, 3)
            try:
                handle = msvcrt.get_osfhandle(fd)
                largo = wintypes.DWORD()
                edicion_windows._advapi.GetKernelObjectSecurity(
                    handle, edicion_windows._SECURITY, None, 0, ctypes.byref(largo),
                )
                self.assertGreater(largo.value, 0)
                datos = ctypes.create_string_buffer(largo.value)
                self.assertTrue(edicion_windows._advapi.GetKernelObjectSecurity(
                    handle, edicion_windows._SECURITY, datos, largo, ctypes.byref(largo),
                ))
                return datos.raw
            finally:
                os.close(fd)

        archivo = self.raiz / "seguro.txt"
        archivo.write_text("antes", encoding="utf-8")
        original = descriptor(archivo)
        propuesta = edicion.preparar("w", "archivos_editar", {
            "ruta": archivo.name, "texto_antiguo": "antes", "texto_nuevo": "después",
        })
        edicion.aplicar("w", propuesta)
        self.assertEqual(descriptor(archivo), original)

    @unittest.skipUnless(os.name == "nt", "Requiere Windows")
    def test_windows_rechaza_alias_corto_de_directorio_excluido(self):
        import ctypes
        from ctypes import wintypes

        carpeta = self.raiz / ".venv-linux"
        carpeta.mkdir()
        funcion = ctypes.WinDLL("kernel32", use_last_error=True).GetShortPathNameW
        funcion.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD]
        funcion.restype = wintypes.DWORD
        buffer = ctypes.create_unicode_buffer(32768)
        self.assertTrue(funcion(str(carpeta), buffer, len(buffer)))
        nombre = Path(buffer.value).name
        if nombre.casefold() == carpeta.name.casefold():
            self.skipTest("El sistema de archivos no ofrece alias cortos.")
        with self.assertRaises(edicion.ErrorEdicion):
            edicion.preparar("w", "archivos_crear", {"ruta": nombre + "/x", "contenido": "x"})
        self.assertEqual(list(carpeta.iterdir()), [])

    @unittest.skipUnless(os.name == "nt", "Requiere Windows")
    def test_windows_no_reemplaza_archivo_de_solo_lectura(self):
        archivo = self.raiz / "solo-lectura.txt"
        archivo.write_text("antes", encoding="utf-8")
        archivo.chmod(0o444)
        try:
            propuesta = edicion.preparar("w", "archivos_editar", {
                "ruta": archivo.name, "texto_antiguo": "antes", "texto_nuevo": "después",
            })
            with self.assertRaises(edicion.ErrorEdicion):
                edicion.aplicar("w", propuesta)
            self.assertEqual(archivo.read_text(encoding="utf-8"), "antes")
        finally:
            archivo.chmod(0o666)
