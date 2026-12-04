import os
import subprocess
import sys
from pathlib import Path


def test_demo_funciona_sin_servidor():
    raiz = Path(__file__).resolve().parents[1]
    resultado = subprocess.run(
        [sys.executable, str(raiz / "cli" / "demo_visual.py")],
        cwd=raiz, capture_output=True, text=True, encoding="utf-8",
        env={**os.environ, "NO_COLOR": "", "PYTHONIOENCODING": "utf-8"}, timeout=10,
    )
    assert resultado.returncode == 0, resultado.stderr
    for texto in (
        "Tú", "Asistente", "print", "Preparación", "Párrafo 20", "Error:",
        "Aviso:", "+hola, mundo", "Agente:", "Skills:", "Entrada simulada",
    ):
        assert texto in resultado.stdout
    assert "\x1b[" not in resultado.stdout
