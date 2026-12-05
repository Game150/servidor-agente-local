import io
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path
from unittest.mock import Mock, patch

import pytest
from prompt_toolkit import PromptSession
from prompt_toolkit.data_structures import Size
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output.vt100 import Vt100_Output
from rich.console import Console

import chat_cli
from cli.entrada import _enmarcar_sesion, _modo_simple, _teclas_entrada


def test_recuadro_crece_y_respeta_ancho_y_pegado():
    for ancho in (40, 150):
        pantalla = io.StringIO()
        with create_pipe_input() as entrada:
            salida = Vt100_Output(
                pantalla, lambda: Size(rows=24, columns=ancho), term="xterm", enable_cpr=False,
            )
            sesion = PromptSession(
                input=entrada, output=salida, multiline=True, key_bindings=_teclas_entrada(),
            )
            _enmarcar_sesion(sesion)
            entrada.send_text("uno\x1b\rintermedio\x1b[200~\ndos\ntres\x1b[201~\r")
            assert sesion.prompt("> ") == "uno\nintermedio\ndos\ntres"
        dibujo = pantalla.getvalue()
        assert all(esquina in dibujo for esquina in "╭╮╰╯")
        assert len(re.search(r"╭(─+)", dibujo).group(1)) == min(ancho, 100) - 2
        assert dibujo.count("│") >= 8
        assert "intermedio" in dibujo and "tres" in dibujo


def test_modos_sin_recuadro_dinamico():
    for simple, no_color in ((True, False), (False, True)):
        entorno = {"NO_COLOR": ""} if no_color else {}
        with patch.dict(os.environ, entorno, clear=True), patch(
            "chat_cli._es_terminal", return_value=True,
        ), patch("cli.entrada._salida_utf8", return_value=True), patch(
            "chat_cli.PromptSession",
        ) as sesion, patch("chat_cli._enmarcar_sesion") as enmarcar, patch(
            "chat_cli.console", Console(file=io.StringIO(), width=60),
        ) as consola:
            sesion.return_value.prompt.return_value = "hola"
            assert chat_cli.ChatCLI(None, simple=simple)._leer_entrada() == "hola"
        enmarcar.assert_not_called()
        assert sesion.call_args.kwargs["style"] is None
        texto = consola.file.getvalue()
        assert ("Entrada" in texto) is simple
        assert not any(caracter in texto for caracter in "╭╮╰╯")
        if simple:
            assert "+" in texto


@pytest.mark.parametrize(("tecla", "excepcion"), [("\x03", KeyboardInterrupt), ("\x04", EOFError)])
def test_recuadro_preserva_ctrl_c_y_ctrl_d(tecla, excepcion):
    with create_pipe_input() as entrada:
        pantalla = io.StringIO()
        sesion = PromptSession(
            input=entrada,
            output=Vt100_Output(pantalla, lambda: Size(rows=24, columns=60), enable_cpr=False),
            multiline=True, key_bindings=_teclas_entrada(),
        )
        _enmarcar_sesion(sesion)
        entrada.send_text(tecla)
        with pytest.raises(excepcion):
            sesion.prompt("> ")


def test_recuadro_preserva_autocompletado():
    with create_pipe_input() as entrada:
        pantalla = io.StringIO()
        sesion = PromptSession(
            input=entrada,
            output=Vt100_Output(pantalla, lambda: Size(rows=24, columns=60), enable_cpr=False),
            multiline=True, key_bindings=_teclas_entrada(),
            completer=chat_cli.CompletadorCLI(chat_cli.ChatCLI(None)),
            complete_while_typing=False,
        )
        _enmarcar_sesion(sesion)

        def escribir():
            entrada.send_text("/ayu\t")
            limite = time.monotonic() + 3
            while sesion.default_buffer.complete_state is None and time.monotonic() < limite:
                time.sleep(0.01)
            entrada.send_text("\t")
            while sesion.default_buffer.text != "/ayuda" and time.monotonic() < limite:
                time.sleep(0.01)
            entrada.send_text("\r")

        hilo = threading.Thread(target=escribir)
        hilo.start()
        try:
            assert sesion.prompt("> ") == "/ayuda"
        finally:
            hilo.join()


def test_se_activa_el_modo_simple_por_entorno_o_codificacion():
    with patch.dict(os.environ, {"CLI_SIMPLE": "1"}, clear=True), patch(
        "cli.entrada._salida_utf8", return_value=True,
    ):
        assert _modo_simple()
    with patch.dict(os.environ, {}, clear=True), patch("cli.entrada._salida_utf8", return_value=False):
        assert _modo_simple()


def test_demo_admite_salida_ascii_estricta():
    raiz = Path(__file__).resolve().parents[1]
    resultado = subprocess.run(
        [sys.executable, str(raiz / "cli" / "demo_visual.py"), "--simple"],
        cwd=raiz, capture_output=True, env={**os.environ, "PYTHONIOENCODING": "ascii:strict"}, timeout=10,
    )
    assert resultado.returncode == 0, resultado.stderr.decode("ascii", errors="replace")
    assert b"Entrada simulada" in resultado.stdout
    assert b"\x1b[" not in resultado.stdout


def test_ayuda_expone_modo_simple():
    raiz = Path(__file__).resolve().parents[1]
    resultado = subprocess.run(
        [sys.executable, str(raiz / "chat_cli.py"), "--help"],
        cwd=raiz, capture_output=True, text=True, timeout=10,
    )
    assert resultado.returncode == 0
    assert "--simple" in resultado.stdout


def test_opcion_simple_llega_al_chat():
    with patch("chat_cli.ClienteAPI") as cliente, patch("chat_cli.ChatCLI") as clase:
        cliente.return_value.__enter__.return_value = Mock()
        assert chat_cli.main(["--server", "http://localhost", "--simple"]) == 0
    assert clase.call_args.kwargs["simple"] is True
