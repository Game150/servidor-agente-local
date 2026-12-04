from rich import box

from cli import tema


def test_tema_tiene_variantes_simples():
    assert tema.borde(False) == box.ROUNDED
    assert tema.borde(True) == box.ASCII
    for nombre in tema.SIMBOLOS:
        assert tema.simbolo(nombre, True).isascii()
        assert tema.simbolo(nombre, False)
