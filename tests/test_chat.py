import json
import io
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest
from rich.console import Console

import chat
from app.nucleo import config


def test_streaming_muestra_razonamiento_y_conserva_proyecto(monkeypatch, capsys):
    tiempos = iter([0.0, 1.0, 3.0])
    monkeypatch.setattr(chat, "time", SimpleNamespace(monotonic=lambda: next(tiempos)))
    peticiones = []
    eventos = [{"reasoning_content": "Analizo."}] + [
        {"content": parte} for parte in ("uno", " dos", " tres", " cuatro", " cinco")
    ]
    cuerpo = "".join(
        "data: " + json.dumps({"choices": [{"delta": evento}]}) + "\n\n"
        for evento in eventos
    ) + 'data: {"choices":[{"delta":{},"finish_reason":"stop"}],"timings":{"predicted_per_second":55.2}}\n\n' + "data: [DONE]\n\n"

    def responder(request):
        peticiones.append(json.loads(request.content))
        return httpx.Response(200, content=cuerpo.encode("utf-8"))

    with httpx.Client(transport=httpx.MockTransport(responder)) as cliente:
        texto = chat.responder(cliente, "agente", [{"role": "user", "content": "hola"}], "dos")
    salida = capsys.readouterr().out
    assert texto == "uno dos tres cuatro cinco"
    assert peticiones[0]["proyecto"] == "dos"
    assert "[pensando]" in salida and "Analizo." in salida
    assert "primer contenido: 1.0 s" in salida
    assert "motor: 55.2 tok/s" in salida
    assert "\033[" not in salida


def test_codigo_markdown_con_delimitadores_divididos(monkeypatch):
    salida = io.StringIO()
    monkeypatch.setattr(chat, "console", Console(file=salida, force_terminal=True, width=80))
    pantalla = chat.Pantalla()
    pantalla.escribir("antes\n``")
    pantalla.escribir("`python\nprint")
    pantalla.escribir("(1)\n```\ndespues")
    pantalla.detener()
    assert "print" in salida.getvalue()
    assert "despues" in salida.getvalue()
    assert "\033[" in salida.getvalue()


def test_streaming_no_terminal_no_espera_al_final(monkeypatch):
    salida = io.StringIO()
    monkeypatch.setattr(chat, "console", Console(file=salida, force_terminal=False))
    pantalla = chat.Pantalla()
    pantalla.escribir("Hola")
    assert salida.getvalue() == "Hola"
    pantalla.escribir(" mundo")
    pantalla.detener()
    assert salida.getvalue() == "Hola mundo"


def test_stream_http_muestra_fragmentos_antes_del_final(monkeypatch):
    salida = io.StringIO()
    monkeypatch.setattr(chat, "console", Console(file=salida, force_terminal=False))

    class Flujo(httpx.SyncByteStream):
        def __iter__(self):
            yield b'data: {"choices":[{"delta":{"content":"primero"}}]}\n\n'
            assert "primero" in salida.getvalue()
            yield b'data: {"choices":[{"delta":{"content":" segundo"},"finish_reason":"stop"}]}\n\n'
            assert "primero segundo" in salida.getvalue()
            yield b"data: [DONE]\n\n"

    with httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(200, stream=Flujo()))) as cliente:
        assert chat.responder(cliente, "agente", []) == "primero segundo"


def test_confirmacion_muestra_opciones_literalmente(monkeypatch):
    salida = io.StringIO()
    monkeypatch.setattr(chat, "console", Console(file=salida, force_terminal=False))
    monkeypatch.setattr("builtins.input", lambda *args: "s")
    assert chat._confirmar_edicion("archivo.py", "-antes\n+despues")
    assert "[s/N]" in salida.getvalue()


def test_error_http_detiene_espera(monkeypatch, capsys):
    espera = Mock()
    monkeypatch.setattr(chat, "Espera", lambda texto: espera)
    transporte = httpx.MockTransport(lambda request: httpx.Response(503, text="no disponible"))
    with httpx.Client(transport=transporte) as cliente:
        assert chat.responder(cliente, "agente", []) == ""
    espera.iniciar.assert_called_once()
    assert espera.detener.called
    assert "Error 503: no disponible" in capsys.readouterr().out


def test_error_sse_no_guarda_respuesta_parcial(monkeypatch, capsys):
    datos = (
        'data: {"choices":[{"delta":{"content":"parcial"}}]}\n\n'
        'data: {"error":{"message":"motor interrumpido"}}\n\n'
        'data: [DONE]\n\n'
    )
    transporte = httpx.MockTransport(lambda request: httpx.Response(200, text=datos))
    with httpx.Client(transport=transporte) as cliente:
        assert chat.responder(cliente, "agente", []) == ""
    assert "Error del servidor: motor interrumpido" in capsys.readouterr().out


def test_stream_sin_terminar_se_informa(monkeypatch, capsys):
    datos = 'data: {"choices":[{"delta":{"content":"parcial"}}]}\n\n'
    transporte = httpx.MockTransport(lambda request: httpx.Response(200, text=datos))
    with httpx.Client(transport=transporte) as cliente:
        assert chat.responder(cliente, "agente", []) == ""
    assert "servidor cerró el streaming sin finalizar" in capsys.readouterr().out


def test_limite_sin_respuesta_final_se_informa(monkeypatch, capsys):
    datos = (
        'data: {"choices":[{"delta":{"reasoning_content":"pensando"}}]}\n\n'
        'data: {"choices":[{"delta":{},"finish_reason":"length"}]}\n\n'
        'data: [DONE]\n\n'
    )
    transporte = httpx.MockTransport(lambda request: httpx.Response(200, text=datos))
    with httpx.Client(transport=transporte) as cliente:
        assert chat.responder(cliente, "agente", []) == ""
    salida = capsys.readouterr().out
    assert "límite de tokens" in salida
    assert "no se recibió una respuesta final" in salida


def test_ayuda_y_seleccion_de_proyecto(monkeypatch, capsys):
    monkeypatch.setattr(chat, "configurar_terminal", lambda: None)
    monkeypatch.setattr(chat, "elegir_agente", lambda cliente: "agente")
    monkeypatch.setattr(chat, "elegir_proyecto", lambda cliente: "dos")
    monkeypatch.setattr(chat, "preparar_herramientas", lambda cliente, agente, proyecto: None)
    responder = Mock(return_value="respuesta")
    monkeypatch.setattr(chat, "responder", responder)
    entradas = iter(["/proyecto", "/ayuda", "hola", "/salir"])
    monkeypatch.setattr("builtins.input", lambda *args: next(entradas))
    chat.main()
    assert responder.call_args.args[3] == "dos"
    assert "/proyecto cambia de proyecto" in " ".join(capsys.readouterr().out.split())


@pytest.mark.parametrize("proyectos", [
    {"proyectos": ["uno", "dos"], "predeterminado": "uno"},
    {"proyectos": [], "predeterminado": None},
])
def test_listar_proyectos_no_pide_seleccion_ni_cambia_conversacion(monkeypatch, capsys, proyectos):
    monkeypatch.setattr(chat, "configurar_terminal", lambda: None)
    monkeypatch.setattr(chat, "elegir_agente", lambda cliente: "agente")
    monkeypatch.setattr(chat, "preparar_herramientas", lambda cliente, agente, proyecto: None)
    conversaciones = []

    def responder_turno(cliente, agente, mensajes, proyecto, contexto):
        conversaciones.append([m["content"] for m in mensajes])
        return "respuesta"

    responder = Mock(side_effect=responder_turno)
    monkeypatch.setattr(chat, "responder", responder)
    transporte = httpx.MockTransport(lambda request: httpx.Response(200, json=proyectos))
    cliente = httpx.Client(transport=transporte)
    monkeypatch.setattr(chat.httpx, "Client", lambda **kwargs: cliente)
    entradas = iter(["hola", "/proyectos", "sigue", "/salir"])
    monkeypatch.setattr("builtins.input", lambda *args: next(entradas))
    chat.main()
    assert responder.call_count == 2
    assert conversaciones[-1] == ["hola", "respuesta", "sigue"]
    assert responder.call_args.args[3] is None
    salida = capsys.readouterr().out
    assert "Proyecto (Enter cancela)" not in salida
    if proyectos["proyectos"]:
        assert "uno (predeterminado)" in salida and "dos" in salida
    else:
        assert "No hay proyectos configurados." in salida


def test_listar_proyectos_informa_error(monkeypatch, capsys):
    monkeypatch.setattr(chat, "configurar_terminal", lambda: None)
    monkeypatch.setattr(chat, "elegir_agente", lambda cliente: "agente")
    transporte = httpx.MockTransport(lambda request: httpx.Response(503))
    cliente = httpx.Client(transport=transporte)
    monkeypatch.setattr(chat.httpx, "Client", lambda **kwargs: cliente)
    entradas = iter(["/proyectos", "/salir"])
    monkeypatch.setattr("builtins.input", lambda *args: next(entradas))
    chat.main()
    assert "No pude consultar los proyectos" in capsys.readouterr().out


def test_alias_y_comando_desconocido_no_llegan_al_modelo(monkeypatch, capsys):
    monkeypatch.setattr(chat, "configurar_terminal", lambda: None)
    monkeypatch.setattr(chat, "elegir_agente", lambda cliente: "agente")
    monkeypatch.setattr(chat, "preparar_herramientas", lambda cliente, agente, proyecto: None)
    conversaciones = []

    def responder_turno(cliente, agente, mensajes, proyecto, contexto):
        conversaciones.append((proyecto, [m["content"] for m in mensajes]))
        return "respuesta"

    monkeypatch.setattr(chat, "responder", responder_turno)
    transporte = httpx.MockTransport(lambda request: httpx.Response(
        200, json={"proyectos": ["documentos"], "predeterminado": "documentos"}
    ))
    cliente = httpx.Client(transport=transporte)
    monkeypatch.setattr(chat.httpx, "Client", lambda **kwargs: cliente)
    entradas = iter(["hola", "/projectos", "/ayudaa", "sigue", "/projecto documentos", "nuevo", "/salir"])
    monkeypatch.setattr("builtins.input", lambda *args: next(entradas))
    chat.main()
    assert conversaciones == [
        (None, ["hola"]),
        (None, ["hola", "respuesta", "sigue"]),
        ("documentos", ["nuevo"]),
    ]
    salida = capsys.readouterr().out
    assert "documentos (predeterminado)" in salida
    assert "Comando desconocido" in salida and "¿Quisiste decir /ayuda?" in salida


def test_comando_rechaza_rutas_y_acepta_solo_nombres(monkeypatch, capsys):
    monkeypatch.setattr(chat, "configurar_terminal", lambda: None)
    monkeypatch.setattr(chat, "elegir_agente", lambda cliente: "agente")
    monkeypatch.setattr(chat, "preparar_herramientas", lambda cliente, agente, proyecto: None)
    responder = Mock(return_value="respuesta")
    monkeypatch.setattr(chat, "responder", responder)
    transporte = httpx.MockTransport(lambda request: httpx.Response(
        200, json={"proyectos": ["minecraft"], "predeterminado": "minecraft"}
    ))
    cliente = httpx.Client(transport=transporte)
    monkeypatch.setattr(chat.httpx, "Client", lambda **kwargs: cliente)
    entradas = iter([r"/proyecto M:\minecraft-servers", "/proyecto minecraft", "hola", "/salir"])
    monkeypatch.setattr("builtins.input", lambda *args: next(entradas))
    chat.main()
    responder.assert_called_once()
    assert responder.call_args.args[3] == "minecraft"
    assert responder.call_args.args[2][0]["content"] == "hola"
    assert "Proyecto inválido. Usa un nombre configurado: minecraft." in capsys.readouterr().out


def test_esperar_api_reintenta_hasta_estar_lista(monkeypatch):
    reloj = [0.0]
    monkeypatch.setattr(chat, "time", SimpleNamespace(
        monotonic=lambda: reloj[0],
        sleep=lambda segundos: reloj.__setitem__(0, reloj[0] + segundos),
    ))
    intentos = []

    def servidor(request):
        intentos.append(request.url.path)
        if len(intentos) == 1:
            raise httpx.ConnectError("servidor aún no disponible", request=request)
        return httpx.Response(200, json={"status": "ok"})

    with httpx.Client(transport=httpx.MockTransport(servidor)) as cliente:
        chat.esperar_api(cliente, timeout=1)
    assert intentos == ["/health", "/health"]


def test_esperar_api_informa_timeout(monkeypatch):
    reloj = [0.0]
    monkeypatch.setattr(chat, "time", SimpleNamespace(
        monotonic=lambda: reloj[0],
        sleep=lambda segundos: reloj.__setitem__(0, reloj[0] + segundos),
    ))

    def servidor(request):
        raise httpx.ConnectError("conexión rechazada", request=request)

    with httpx.Client(transport=httpx.MockTransport(servidor)) as cliente:
        with pytest.raises(TimeoutError, match="conexión rechazada"):
            chat.esperar_api(cliente, timeout=1)


def test_arranque_local_usa_clave_del_servidor(monkeypatch):
    monkeypatch.setattr(chat, "configurar_terminal", lambda: None)
    monkeypatch.setattr(chat, "CABECERAS", {})
    monkeypatch.setattr(config, "API_KEY", "clave-prueba")
    esperar = Mock()
    monkeypatch.setattr(chat, "esperar_api", esperar)
    elegir = Mock(return_value="agente")
    monkeypatch.setattr(chat, "elegir_agente", elegir)
    monkeypatch.setattr("builtins.input", lambda *args: "/salir")
    chat.main(esperar_servidor=True)
    esperar.assert_called_once()
    elegir.assert_called_once()
    assert chat.CABECERAS == {"Authorization": "Bearer clave-prueba"}
