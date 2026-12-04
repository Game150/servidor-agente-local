import io

from rich.console import Console

from cli.vista import MarkdownChat


def test_codigo_y_tabla_tienen_bordes_y_lenguaje():
    salida = io.StringIO()
    consola = Console(file=salida, force_terminal=True, color_system=None, width=70)
    consola.print(MarkdownChat("```python\nprint('hola')\n```\n\n| A | B |\n| - | - |\n| x | y |"))
    texto = salida.getvalue()
    assert "python" in texto and "print" in texto
    assert texto.count("╭") >= 2
    assert "x" in texto and "y" in texto


def test_codigo_y_tabla_degradan_a_ascii():
    salida = io.StringIO()
    consola = Console(file=salida, width=50)
    opciones = consola.options
    opciones.encoding = "ascii"
    texto = "".join(segmento.text for segmento in consola.render(
        MarkdownChat("```text\nhola\n```\n\n| A | B |\n| - | - |\n| x | y |"), opciones,
    ))
    assert "+" in texto
    assert "╭" not in texto
