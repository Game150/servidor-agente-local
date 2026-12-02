import os
import unittest
from pathlib import Path

from app.nucleo.ruta_portable import RutaPortable


class RutaPortableTests(unittest.TestCase):
    def test_normaliza_separadores_mixtos(self):
        for ruta in (
            "modelos/Qwen/modelo.gguf",
            r"modelos\Qwen\modelo.gguf",
            r"modelos\Qwen/modelo.gguf",
        ):
            with self.subTest(ruta=ruta):
                self.assertEqual(
                    RutaPortable.normalizar(ruta), "modelos/Qwen/modelo.gguf",
                )
                self.assertEqual(
                    RutaPortable.convertir(ruta),
                    Path("modelos") / "Qwen" / "modelo.gguf",
                )

    @unittest.skipIf(os.name == "nt", "Las rutas con unidad Windows son nativas en Windows.")
    def test_rechaza_unidad_windows_en_sistemas_posix(self):
        with self.assertRaisesRegex(ValueError, "unidad de Windows"):
            RutaPortable.convertir(r"C:\modelos\modelo.gguf")
