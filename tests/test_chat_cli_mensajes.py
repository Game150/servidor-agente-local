import io

from rich.console import Console

from cli.vista import mostrar_usuario, mostrar_encabezado, mostrar_pie


def test_mensajes_se_envuelven_y_pie_conserva_tokens():
    salida = io.StringIO()
    consola = Console(file=salida, force_terminal=True, color_system=None, width=30)
    mostrar_usuario(consola, "primera palabra " * 7)
    mostrar_encabezado(consola, "agente")
    mostrar_pie(consola, 1.2, 99)
    texto = salida.getvalue()
    assert "Tú" in texto and "agente" in texto and "99 tokens" in texto
    assert texto.count("primera") == 7
    assert all(len(linea) <= 30 for linea in texto.splitlines())


def test_usuario_en_texto_simple_no_usa_panel():
    salida = io.StringIO()
    mostrar_usuario(Console(file=salida, width=40), "hola")
    assert "Tú" in salida.getvalue() and "hola" in salida.getvalue()
    assert "╭" not in salida.getvalue()
