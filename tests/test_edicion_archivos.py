import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app.servicios import edicion_archivos as edicion


@unittest.skipUnless(os.name == "posix" and hasattr(os, "O_NOFOLLOW"), "Requiere POSIX con O_NOFOLLOW")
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
        archivo.chmod(0o640)
        propuesta = edicion.preparar("w", "archivos_editar", {
            "ruta": "a.txt", "texto_antiguo": "hola", "texto_nuevo": "adiós",
        })
        self.assertEqual(archivo.read_text(encoding="utf-8"), "hola\n")
        edicion.aplicar("w", propuesta)
        self.assertEqual(archivo.read_text(encoding="utf-8"), "adiós\n")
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
        (self.raiz / "enlace").symlink_to(externo, target_is_directory=True)
        for ruta in ("../externo/x", ".git/config", "enlace/x"):
            with self.subTest(ruta=ruta), self.assertRaises(edicion.ErrorEdicion):
                edicion.preparar("w", "archivos_crear", {"ruta": ruta, "contenido": "x"})
        with self.assertRaises(edicion.ErrorEdicion):
            edicion.preparar("w", "archivos_editar", {
                "ruta": "a.txt", "texto_antiguo": "a", "texto_nuevo": "b",
            })

    def test_sustitucion_por_enlace_entre_propuesta_y_aprobacion_se_rechaza(self):
        archivo = self.raiz / "a.txt"
        externo = Path(self.temporal.name) / "otro.txt"
        archivo.write_text("original", encoding="utf-8")
        externo.write_text("fuera", encoding="utf-8")
        propuesta = edicion.preparar("w", "archivos_editar", {
            "ruta": "a.txt", "texto_antiguo": "original", "texto_nuevo": "cambio",
        })
        archivo.unlink()
        archivo.symlink_to(externo)
        with self.assertRaises(edicion.ErrorEdicion):
            edicion.aplicar("w", propuesta)
        self.assertEqual(externo.read_text(encoding="utf-8"), "fuera")

    def test_vista_identifica_controles_y_ausencia_de_salto(self):
        vista = edicion._vista("antes\n", "a\x1b[2J", "texto")
        self.assertIn("\\u001b[2J", vista)
        self.assertIn("Sin salto de línea", vista)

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
