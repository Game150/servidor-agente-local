from unittest.mock import patch

from prompt_toolkit import PromptSession
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput
from prompt_toolkit.styles import Style
from pygments.token import Number, String

from cli import aplicacion, demo_visual, tema
from cli.entrada import _ayuda_entrada, _enmarcar_sesion, _teclas_entrada


def _contrastes(color):
    colores = [int(color[i:i + 2], 16) / 255 for i in (0, 2, 4)]
    valores = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in colores]
    luminancia = sum(c * peso for c, peso in zip(valores, (0.2126, 0.7152, 0.0722)))
    return (luminancia + 0.05) / 0.05, 1.05 / (luminancia + 0.05)


def test_textos_secundarios_y_codigo_tienen_contraste_en_ambos_fondos():
    colores = [tema.ATENUADO[1:]]
    colores.extend(tema.TemaCodigo.style_for_token(token)["color"] for token in (String, Number))
    for color in colores:
        assert min(_contrastes(color)) >= 4.5


def test_placeholder_real_usa_el_estilo_configurado():
    celdas = []
    captura = []
    with create_pipe_input() as entrada:
        sesion = PromptSession(
            input=entrada, output=DummyOutput(), multiline=True, placeholder=tema.PT_PLACEHOLDER,
            style=Style.from_dict(tema.PT_ESTILOS), key_bindings=_teclas_entrada(),
        )
        _enmarcar_sesion(sesion, lambda: "Agente")

        def capturar(app):
            demo_visual._capturar_marco(app, captura)
            pantalla = app.renderer.last_rendered_screen
            if pantalla is not None and not celdas:
                celdas.extend(pantalla.data_buffer[1][x] for x in range(80))

        sesion.app.after_render += capturar
        entrada.send_text("\r")
        sesion.prompt("> ")
    assert "Escribe un mensaje" in "".join(celda.char for celda in celdas)
    assert any("class:placeholder" in celda.style for celda in celdas)
    assert "Escribe un mensaje" in captura[0].plain
    assert len(captura[0].spans) == 1


def test_modo_simple_no_emite_color_en_el_prompt():
    with patch("cli.aplicacion._es_terminal", return_value=True), patch(
        "cli.aplicacion.PromptSession",
    ) as sesion, patch("cli.aplicacion.console") as consola:
        consola.width = 80
        aplicacion.ChatCLI(None, simple=True)._leer_entrada()
    assert sesion.call_args.kwargs["color_depth"] == aplicacion.ColorDepth.DEPTH_1_BIT


def test_ayuda_se_adapta_sin_cortar_los_atajos():
    assert "Tab completar" in _ayuda_entrada(80)
    assert "Alt+Enter" in _ayuda_entrada(50)
    assert "Tab comp" not in _ayuda_entrada(50)
    assert len(_ayuda_entrada(20)) <= 18
    assert _ayuda_entrada(3) == ""
