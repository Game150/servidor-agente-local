import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


RAIZ = Path(__file__).resolve().parent.parent
SHELL = os.environ.get("SHELL_PRUEBA") or (shutil.which("sh") if os.name != "nt" else None)


@unittest.skipUnless(SHELL, "Las pruebas de screen requieren un shell compatible con Unix")
class IniciarServidorScreenTests(unittest.TestCase):
    def setUp(self):
        self.temporal = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporal.cleanup)
        self.raiz = Path(self.temporal.name) / "proyecto"
        self.raiz.mkdir()
        shutil.copy2(RAIZ / "iniciar-servidor-screen.sh", self.raiz)
        (self.raiz / "iniciar-servidor.sh").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        self.bin = Path(self.temporal.name) / "bin"
        self.bin.mkdir()
        screen = self.bin / "screen"
        screen.write_text(
            "#!/bin/sh\n"
            "case \"$1\" in\n"
            "  -q) exit \"${PRUEBA_LISTA:-9}\" ;;\n"
            "  -dmS) printf '%s\\n' \"$@\" > \"$PRUEBA_LOG\"; exit \"${PRUEBA_INICIO:-0}\" ;;\n"
            "  -S) exit \"${PRUEBA_CONSULTA:-0}\" ;;\n"
            "esac\n"
            "exit 1\n",
            encoding="utf-8",
        )
        screen.chmod(0o755)
        self.log = Path(self.temporal.name) / "screen.log"
        self.entorno = os.environ.copy()
        self.entorno["PATH"] = str(self.bin) + os.pathsep + self.entorno.get("PATH", "")
        self.entorno["PRUEBA_LOG"] = self.log.as_posix()

    def ejecutar(self):
        return subprocess.run(
            [SHELL, (self.raiz / "iniciar-servidor-screen.sh").as_posix()],
            cwd=self.temporal.name, env=self.entorno,
            capture_output=True, text=True, timeout=10,
        )

    def test_crea_sesion_con_el_lanzador_existente(self):
        resultado = self.ejecutar()
        self.assertEqual(resultado.returncode, 0, resultado.stderr)
        argumentos = self.log.read_text(encoding="utf-8").splitlines()
        self.assertEqual(argumentos[:4], ["-dmS", "servidor-agente-local", "sh", "-c"])
        self.assertIn("sh ./iniciar-servidor.sh", "\n".join(argumentos[4:]))
        self.assertIn("Comprueba el arranque", resultado.stdout)

    def test_no_inicia_si_ya_hay_sesion(self):
        self.entorno["PRUEBA_LISTA"] = "11"
        resultado = self.ejecutar()
        self.assertNotEqual(resultado.returncode, 0)
        self.assertIn("ya existe una sesion", resultado.stderr)
        self.assertFalse(self.log.exists())

    def test_informa_si_screen_no_crea_la_sesion(self):
        self.entorno["PRUEBA_CONSULTA"] = "1"
        resultado = self.ejecutar()
        self.assertNotEqual(resultado.returncode, 0)
        self.assertIn("no esta disponible", resultado.stderr)
