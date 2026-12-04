import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


RAIZ = Path(__file__).resolve().parent.parent


class PrepararEntornoTests(unittest.TestCase):
    def setUp(self):
        self.temporal = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporal.cleanup)
        self.raiz = Path(self.temporal.name) / "proyecto"
        self.raiz.mkdir()
        self.windows = os.name == "nt"
        self.nombre = "preparar-entorno.cmd" if self.windows else "preparar-entorno.sh"
        shutil.copy2(RAIZ / self.nombre, self.raiz / self.nombre)
        (self.raiz / "requirements.txt").write_text("ejemplo>=1\n", encoding="utf-8")
        self.paquetes = Path(self.temporal.name) / "paquetes"
        pip = self.paquetes / "pip"
        pip.mkdir(parents=True)
        (pip / "__init__.py").write_text("", encoding="utf-8")
        (pip / "__main__.py").write_text(
            "import json, os, sys\n"
            "with open(os.environ['PRUEBA_PIP_LOG'], 'a', encoding='utf-8') as archivo:\n"
            "    archivo.write(json.dumps({'args': sys.argv[1:], 'prefix': sys.prefix, 'cwd': os.getcwd()}) + '\\n')\n"
            "if os.environ.get('PRUEBA_PIP_FALLO') == '1':\n"
            "    sys.exit(7)\n",
            encoding="utf-8",
        )
        self.log = Path(self.temporal.name) / "pip.log"
        self.entorno = os.environ.copy()
        self.entorno.pop("PYTHONHOME", None)
        self.entorno["PYTHONPATH"] = str(self.paquetes)
        self.entorno["PRUEBA_PIP_LOG"] = str(self.log)
        self.entorno["PATH"] = str(Path(sys.executable).parent) + os.pathsep + self.entorno.get("PATH", "")

    def ejecutar(self):
        script = str(self.raiz / self.nombre)
        comando = [os.environ.get("COMSPEC", "cmd.exe"), "/d", "/c", script] if self.windows else ["sh", script]
        return subprocess.run(
            comando, cwd=self.temporal.name, env=self.entorno,
            capture_output=True, text=True, timeout=120,
        )

    def test_scripts_linux_usan_finales_de_linea_lf(self):
        for nombre in ("preparar-entorno.sh", "chat-cli.sh", "iniciar-servidor.sh", "iniciar-servidor-screen.sh"):
            with self.subTest(script=nombre):
                self.assertNotIn(b"\r\n", (RAIZ / nombre).read_bytes())

    def test_crea_y_reutiliza_entorno_actualizando_y_comprobando_dependencias(self):
        primero = self.ejecutar()
        self.assertEqual(primero.returncode, 0, primero.stdout + primero.stderr)
        segundo = self.ejecutar()
        self.assertEqual(segundo.returncode, 0, segundo.stdout + segundo.stderr)
        registros = [json.loads(linea) for linea in self.log.read_text(encoding="utf-8").splitlines()]
        self.assertEqual([registro["args"] for registro in registros], [
            ["install", "--upgrade", "-r", "requirements.txt"], ["check"],
        ] * 2)
        entorno = self.raiz / (".venv" if self.windows else ".venv-linux")
        for registro in registros:
            self.assertEqual(Path(registro["prefix"]).resolve(), entorno.resolve())
            self.assertEqual(Path(registro["cwd"]).resolve(), self.raiz.resolve())

    def test_no_sobrescribe_entorno_incompleto(self):
        entorno = self.raiz / (".venv" if self.windows else ".venv-linux")
        entorno.mkdir()
        marca = entorno / "no_borrar"
        marca.write_text("conservar", encoding="utf-8")
        resultado = self.ejecutar()
        self.assertNotEqual(resultado.returncode, 0)
        self.assertEqual(marca.read_text(encoding="utf-8"), "conservar")
        self.assertFalse(self.log.exists())

    def test_informa_si_falla_la_instalacion(self):
        self.entorno["PRUEBA_PIP_FALLO"] = "1"
        resultado = self.ejecutar()
        self.assertNotEqual(resultado.returncode, 0)
        self.assertIn("Error:", resultado.stdout + resultado.stderr)
        registros = [json.loads(linea) for linea in self.log.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(registros[0]["args"], ["install", "--upgrade", "-r", "requirements.txt"])
        self.assertEqual(len(registros), 1)
