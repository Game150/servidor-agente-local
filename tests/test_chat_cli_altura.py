import io

from prompt_toolkit import PromptSession
from prompt_toolkit.completion import WordCompleter
from prompt_toolkit.data_structures import Size
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output.vt100 import Vt100_Output

from cli.entrada import _altura_entrada, _enmarcar_sesion, _teclas_entrada


def test_altura_reacciona_a_lineas_anchura_y_limites():
    assert _altura_entrada("", 30, 80) == 1
    assert _altura_entrada("uno\ndos\n", 30, 80) == 3
    assert _altura_entrada("x" * 50, 30, 20) == 4
    assert _altura_entrada("x\n" * 40, 24, 80) == 8
    assert _altura_entrada("x\n" * 40, 100, 80) == 10
    assert _altura_entrada("hola", 2, 10) == 1


def test_marco_limita_altura_con_completador_y_conserva_pegado():
    pantalla = io.StringIO()
    with create_pipe_input() as entrada:
        salida = Vt100_Output(pantalla, lambda: Size(rows=24, columns=80), enable_cpr=False)
        sesion = PromptSession(
            input=entrada, output=salida, multiline=True, completer=WordCompleter(["/ayuda"]),
            complete_while_typing=False, validate_while_typing=False, key_bindings=_teclas_entrada(),
        )
        _enmarcar_sesion(sesion, lambda: "agente")
        assert sesion.reserve_space_for_menu == 0
        dimension = sesion.app.layout.container.children[0].height
        assert dimension().preferred == 3
        sesion.default_buffer.text = "a\nb\nc"
        assert dimension().preferred == 5
        sesion.default_buffer.reset()
        entrada.send_text("\x1b[200~" + "\n".join(str(n) for n in range(20)) + "\x1b[201~\r")
        assert sesion.prompt("> ").splitlines() == [str(n) for n in range(20)]
