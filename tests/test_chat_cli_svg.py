import os
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import patch

from prompt_toolkit import PromptSession
from prompt_toolkit.output import DummyOutput
from rich.console import Console

from cli import aplicacion, demo_visual


def test_demo_exporta_svg_sin_servidor(tmp_path):
    raiz = Path(__file__).resolve().parents[1]
    archivo = tmp_path / "demo.svg"
    resultado = subprocess.run(
        [sys.executable, str(raiz / "cli" / "demo_visual.py"), "--svg", str(archivo)],
        cwd=raiz, capture_output=True, text=True, encoding="utf-8",
        env={**os.environ, "NO_COLOR": "", "PYTHONIOENCODING": "utf-8"}, timeout=10,
    )
    assert resultado.returncode == 0, resultado.stderr
    raiz_svg = ET.parse(archivo).getroot()
    assert raiz_svg.tag.endswith("svg")
    contenido = "".join(raiz_svg.itertext()).replace("\u00a0", " ")
    for texto in ("Asistente", "Párrafo 20", "Entrada", "Error"):
        assert texto in contenido


def test_error_al_guardar_svg_no_se_oculta(tmp_path):
    raiz = Path(__file__).resolve().parents[1]
    resultado = subprocess.run(
        [sys.executable, str(raiz / "cli" / "demo_visual.py"), "--svg", str(tmp_path / "ausente" / "x.svg")],
        cwd=raiz, capture_output=True, text=True, encoding="utf-8", timeout=10,
    )
    assert resultado.returncode != 0
    assert "FileNotFoundError" in resultado.stderr


def test_exporta_el_marco_interactivo_real_sin_imprimirlo_dos_veces():
    def crear_sesion(**kwargs):
        return PromptSession(output=DummyOutput(), **kwargs)

    consola = Console(record=True)
    cli = aplicacion.ChatCLI(None)
    cli.agente = "Demo"
    with patch("cli.demo_visual.PromptSession", side_effect=crear_sesion), patch(
        "cli.demo_visual.aplicacion._es_terminal", return_value=True,
    ), patch("cli.demo_visual.aplicacion.console", consola), patch.dict("os.environ", {}, clear=True):
        demo_visual.mostrar_entrada(cli, False)
    texto = consola.export_text(clear=False)
    assert "╭ Demo" in texto and "Escribe un mensaje o / para comandos" in texto
    assert "Enter enviar" in texto
