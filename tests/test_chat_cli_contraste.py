from cli import tema
from pygments.token import Generic


def contraste(rgb):
    colores = [int(rgb[i:i + 2], 16) / 255 for i in (0, 2, 4)]
    valores = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in colores]
    luminancia = sum(c * peso for c, peso in zip(valores, (0.2126, 0.7152, 0.0722)))
    return (luminancia + 0.05) / 0.05, 1.05 / (luminancia + 0.05)


def test_colores_clave_son_legibles_en_fondos_claro_y_oscuro():
    colores = [tema.ACENTO.split("#")[1], tema.INFORMACION[1:],
               tema.TemaCodigo.style_for_token(Generic.Deleted)["color"]]
    for color in colores:
        assert min(contraste(color)) >= 4.4


def test_simbolos_no_incluyen_variantes_emoji():
    assert tema.simbolo("aviso") == "!"
    assert tema.simbolo("informacion") == "i"
    assert all("\ufe0f" not in par[0] for par in tema.SIMBOLOS.values())
