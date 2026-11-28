import json
import io
import base64
import time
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


def test_historial_compactado_se_reutiliza_solo_en_su_conversacion():
    peticiones = []
    compactado = [{"role": "user", "content": "Resumen: objetivo anterior"},
                  {"role": "user", "content": "continuar"}]

    def servidor(request):
        peticiones.append(json.loads(request.content))
        eventos = []
        if len(peticiones) == 1:
            eventos.append({"contexto_compactado": {"messages": compactado}})
        eventos.append({"choices": [{"delta": {"content": "respuesta"}, "finish_reason": "stop"}]})
        return httpx.Response(200, text="".join(
            "data: " + json.dumps(evento) + "\n\n" for evento in eventos
        ) + "data: [DONE]\n\n")

    primera = [{"role": "user", "content": "antiguo"}, {"role": "assistant", "content": "dato"},
               {"role": "user", "content": "continuar"}]
    segunda = [{"role": "user", "content": "otra sesión"}]
    with httpx.Client(transport=httpx.MockTransport(servidor)) as cliente:
        assert chat.responder(cliente, "agente", primera, "uno") == "respuesta"
        primera.append({"role": "assistant", "content": "respuesta"})
        primera.append({"role": "user", "content": "siguiente"})
        assert chat.responder(cliente, "agente", primera, "uno") == "respuesta"
        assert chat.responder(cliente, "otro", segunda, "dos") == "respuesta"
    assert peticiones[0]["compactar_contexto"] is True
    assert peticiones[1]["messages"][:2] == compactado
    assert peticiones[2]["messages"] == [{"role": "user", "content": "otra sesión"}]


def test_historial_no_cambia_si_stream_falla_tras_compactar():
    historial = [{"role": "user", "content": "original"}]
    datos = (
        'data: {"contexto_compactado":{"messages":[{"role":"user","content":"resumen"}]}}\n\n'
        'data: {"error":{"message":"fallo"}}\n\n'
    )
    with httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(200, text=datos))) as cliente:
        assert chat.responder(cliente, "agente", historial) == ""
    assert historial == [{"role": "user", "content": "original"}]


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

    def responder_turno(cliente, agente, mensajes, proyecto, contexto, sesion=None):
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

    def responder_turno(cliente, agente, mensajes, proyecto, contexto, sesion=None):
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


def test_sin_predeterminado_pide_proyecto_sin_dejar_turno_pendiente(tmp_path, monkeypatch, capsys):
    archivo = tmp_path / "proyectos.yaml"
    archivo.write_text(f"predeterminado: null\nproyectos:\n  - nombre: uno\n    ruta: '{tmp_path}'\n",
                       encoding="utf-8")
    monkeypatch.setattr(config, "PROYECTOS_PATH", archivo)
    monkeypatch.setattr(chat, "URL", "http://127.0.0.1:8000")
    monkeypatch.setattr(chat, "configurar_terminal", lambda: None)
    monkeypatch.setattr(chat, "elegir_agente", lambda _: "agente")
    recibidos = []
    monkeypatch.setattr(chat, "responder", lambda cliente, agente, mensajes, proyecto, contexto, **kwargs:
                        recibidos.append((proyecto, list(mensajes))) or "listo")

    def servidor(request):
        if request.url.path == "/proyectos":
            return httpx.Response(200, json={"proyectos": ["uno"], "predeterminado": None})
        return httpx.Response(200, json={"skills": [], "editar_archivos": False})

    cliente = httpx.Client(transport=httpx.MockTransport(servidor))
    monkeypatch.setattr(chat.httpx, "Client", lambda **kwargs: cliente)
    entradas = iter(["mensaje antes", "/reintentar", "/proyecto uno", "mensaje después", "/salir"])
    monkeypatch.setattr("builtins.input", lambda *args: next(entradas))
    chat.main()
    assert recibidos == [("uno", [{"role": "user", "content": "mensaje después"}])]
    salida = capsys.readouterr().out
    assert "Selecciona un proyecto con /proyecto" in salida
    assert "No hay un turno pendiente" in salida


def test_sin_predeterminado_en_api_remota_exige_seleccion(monkeypatch):
    monkeypatch.setattr(chat, "URL", "https://ejemplo.invalid")
    cliente = httpx.Client(transport=httpx.MockTransport(
        lambda _: httpx.Response(200, json={"proyectos": ["uno"], "predeterminado": None})))
    with cliente:
        with pytest.raises(chat.ProyectoNoSeleccionado):
            chat.preparar_herramientas(cliente, "agente", None)
        assert chat.preparar_herramientas(cliente, "agente", "uno") is None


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


def _flujo(eventos):
    return "".join("data: " + json.dumps(evento) + "\n\n" for evento in eventos) + "data: [DONE]\n\n"


def test_interrupcion_y_respuesta_cortada_no_guardan_fragmentos():
    class Interrumpido(httpx.SyncByteStream):
        def __iter__(self):
            yield b'data: {"choices":[{"delta":{"content":"parcial"}}]}\n\n'
            raise KeyboardInterrupt

    mensajes = [{"role": "user", "content": "pregunta"}]
    sesion = chat.EstadoSesion()
    with httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(200, stream=Interrumpido()))) as cliente:
        assert chat.responder(cliente, "agente", mensajes, sesion=sesion) == ""
    assert sesion.resultado == "interrumpida"
    assert mensajes == [{"role": "user", "content": "pregunta"}]
    cortado = _flujo([{"choices": [{"delta": {"content": "parcial"}, "finish_reason": "length"}]}])
    with httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(200, text=cortado))) as cliente:
        assert chat.responder(cliente, "agente", mensajes, sesion=sesion) == ""
    assert sesion.resultado == "respuesta incompleta"
    assert mensajes == [{"role": "user", "content": "pregunta"}]


def test_reintento_del_cli_reenvia_una_sola_vez_el_mensaje(monkeypatch, capsys):
    monkeypatch.setattr(chat, "configurar_terminal", lambda: None)
    monkeypatch.setattr(chat, "elegir_agente", lambda _: "agente")
    monkeypatch.setattr(chat, "preparar_herramientas", lambda *args: None)
    peticiones = []

    def servidor(request):
        peticiones.append(json.loads(request.content))
        if len(peticiones) == 1:
            return httpx.Response(503, text="no disponible")
        return httpx.Response(200, text=_flujo([
            {"choices": [{"delta": {"content": "Listo"}, "finish_reason": "stop"}]}]))

    cliente = httpx.Client(transport=httpx.MockTransport(servidor))
    monkeypatch.setattr(chat.httpx, "Client", lambda **kwargs: cliente)
    entradas = iter(["pregunta", "otro mensaje", "/reintentar", "/reintentar", "/salir"])
    monkeypatch.setattr("builtins.input", lambda *args: next(entradas))
    chat.main()
    assert len(peticiones) == 2
    assert peticiones[0]["messages"] == peticiones[1]["messages"] == [{"role": "user", "content": "pregunta"}]
    salida = capsys.readouterr().out
    assert "quedó pendiente" in salida
    assert "No hay un turno pendiente" in salida


@pytest.mark.parametrize(("contenido", "mime"), [
    (b"\x89PNG\r\n\x1a\ncontenido", "image/png"),
    (b"\xff\xd8\xffcontenido", "image/jpeg"),
    (b"RIFF\x04\x00\x00\x00WEBPcontenido", "image/webp"),
])
def test_cargar_imagen_con_ruta_con_espacios(tmp_path, contenido, mime):
    ruta = tmp_path / "con espacios.img"
    ruta.write_bytes(contenido)
    parte = chat._cargar_imagen(f'"{ruta}"')
    assert parte == {"type": "image_url", "image_url": {
        "url": f"data:{mime};base64,{base64.b64encode(contenido).decode('ascii')}"}}


def test_cargar_imagen_rechaza_archivo_invalido_y_grande(tmp_path, monkeypatch):
    ruta = tmp_path / "imagen"
    ruta.write_bytes(b"no es imagen")
    with pytest.raises(ValueError, match="PNG, JPEG o WebP"):
        chat._cargar_imagen(str(ruta))
    monkeypatch.setattr(chat, "MAX_IMAGEN", 8)
    ruta.write_bytes(b"\x89PNG\r\n\x1a\nx")
    with pytest.raises(ValueError, match="límite"):
        chat._cargar_imagen(str(ruta))
    with pytest.raises(OSError):
        chat._cargar_imagen(str(tmp_path / "inexistente"))


def test_permisos_multimodales_usan_texto_y_mantienen_lectura():
    contexto = {"grupo": "desarrollo", "editar": True}
    texto = "revisar código"
    multimodal = [{"type": "text", "text": texto},
                  {"type": "image_url", "image_url": {"url": "data:image/png;base64,abc"}}]
    permisos = chat._permisos_chat(contexto, [{"role": "user", "content": texto}])
    assert chat._permisos_chat(contexto, [{"role": "user", "content": multimodal}]) == permisos
    assert "editar_archivo" not in permisos


def test_comprobar_proyector_remoto_no_busca_archivos_locales(monkeypatch, capsys):
    monkeypatch.setattr(chat, "URL", "https://ejemplo.invalid")
    cliente = httpx.Client(transport=httpx.MockTransport(
        lambda _: httpx.Response(200, json={"motor": {"extra_args": ["--mmproj", "/ruta/remota.gguf"]}})))
    with cliente:
        chat._comprobar_proyector(cliente, "agente")
    assert "no se puede comprobar" in capsys.readouterr().out


def test_comprobar_proyector_local_relativo(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(chat, "URL", "http://127.0.0.1:8000")
    monkeypatch.setattr(config, "BASE_DIR", tmp_path)
    ruta = tmp_path / "proyector.gguf"
    ruta.touch()
    cliente = httpx.Client(transport=httpx.MockTransport(
        lambda _: httpx.Response(200, json={"motor": {"extra_args": ["--mmproj=proyector.gguf"]}})))
    with cliente:
        chat._comprobar_proyector(cliente, "agente")
    assert "no se encontró" not in capsys.readouterr().out


@pytest.mark.parametrize("respuesta", [
    {"motor": {"extra_args": ["--mmproj"]}},
    {"motor": {"extra_args": ["--mmproj="]}},
    {"motor": {}},
    [],
])
def test_comprobar_proyector_rechaza_configuracion_invalida(respuesta):
    cliente = httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(200, json=respuesta)))
    with cliente, pytest.raises(ValueError):
        chat._comprobar_proyector(cliente, "agente")


def test_imagen_cli_reintento_compactacion_y_siguiente_turno(tmp_path, monkeypatch):
    ruta = tmp_path / "imagen con espacios.png"
    ruta.write_bytes(b"\x89PNG\r\n\x1a\nimagen")
    monkeypatch.setattr(chat, "configurar_terminal", lambda: None)
    monkeypatch.setattr(chat, "elegir_agente", lambda _: "agente")
    monkeypatch.setattr(chat, "preparar_herramientas", lambda *args: None)
    peticiones = []

    def servidor(request):
        if request.url.path == "/agents/agente":
            return httpx.Response(200, json={"motor": {"extra_args": []}})
        peticiones.append(json.loads(request.content))
        if len(peticiones) == 1:
            return httpx.Response(503, text="no disponible")
        eventos = []
        if len(peticiones) == 2:
            eventos.append({"contexto_compactado": {"messages": peticiones[-1]["messages"]}})
        eventos.append({"choices": [{"delta": {"content": "Listo"}, "finish_reason": "stop"}]})
        return httpx.Response(200, text=_flujo(eventos))

    cliente = httpx.Client(transport=httpx.MockTransport(servidor))
    monkeypatch.setattr(chat.httpx, "Client", lambda **kwargs: cliente)
    entradas = iter([f'/imagen "{ruta}"', "¿Qué muestra?", "/reintentar", "continúa", "/salir"])
    monkeypatch.setattr("builtins.input", lambda *args: next(entradas))
    chat.main()
    assert len(peticiones) == 3
    primero = peticiones[0]["messages"]
    assert primero == peticiones[1]["messages"]
    assert primero[0]["content"][0] == {"type": "text", "text": "¿Qué muestra?"}
    assert primero[0]["content"][1]["image_url"]["url"].startswith("data:image/png;base64,")
    assert peticiones[2]["messages"][:2] == primero + [{"role": "assistant", "content": "Listo"}]


def test_imagen_cancelada_o_invalida_no_altera_historial(tmp_path, monkeypatch):
    ruta = tmp_path / "imagen.png"
    ruta.write_bytes(b"\x89PNG\r\n\x1a\nimagen")
    monkeypatch.setattr(chat, "configurar_terminal", lambda: None)
    monkeypatch.setattr(chat, "elegir_agente", lambda _: "agente")
    monkeypatch.setattr(chat, "preparar_herramientas", lambda *args: None)
    recibidos = []
    monkeypatch.setattr(chat, "responder", lambda cliente, agente, mensajes, *args, **kwargs:
                        recibidos.append(list(mensajes)) or "listo")
    monkeypatch.setattr(chat, "_comprobar_proyector", lambda *args: None)
    entradas = iter([f"/imagen {ruta}", "/cancelar", "/imagen no-existe",
                     f"/imagen {ruta}", "", "hola", "/salir"])
    monkeypatch.setattr("builtins.input", lambda *args: next(entradas))
    chat.main()
    assert recibidos == [[{"role": "user", "content": "hola"}]]


def test_imagen_con_fallo_de_api_no_altera_historial(tmp_path, monkeypatch, capsys):
    ruta = tmp_path / "imagen.png"
    ruta.write_bytes(b"\x89PNG\r\n\x1a\nimagen")
    monkeypatch.setattr(chat, "configurar_terminal", lambda: None)
    monkeypatch.setattr(chat, "elegir_agente", lambda _: "agente")
    monkeypatch.setattr(chat, "preparar_herramientas", lambda *args: None)
    recibidos = []
    monkeypatch.setattr(chat, "responder", lambda cliente, agente, mensajes, *args, **kwargs:
                        recibidos.append(list(mensajes)) or "listo")
    cliente = httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(503)))
    monkeypatch.setattr(chat.httpx, "Client", lambda **kwargs: cliente)
    entradas = iter([f'/imagen "{ruta}"', "hola", "/salir"])
    monkeypatch.setattr("builtins.input", lambda *args: next(entradas))
    chat.main()
    assert recibidos == [[{"role": "user", "content": "hola"}]]
    assert "No se pudo preparar la imagen" in capsys.readouterr().out


def test_imagen_guardada_y_recuperada(tmp_path, monkeypatch):
    monkeypatch.setattr(chat, "DIRECTORIO_CONVERSACIONES", tmp_path)
    mensajes = [{"role": "user", "content": [
        {"type": "text", "text": "describe"},
        {"type": "image_url", "image_url": {"url": "data:image/png;base64,aW1hZ2Vu"}}]}]
    sesion = chat.EstadoSesion(pendiente=True)
    chat.guardar_conversacion("imagen", "agente", None, mensajes, sesion)
    assert chat.cargar_conversacion("imagen")["mensajes"] == mensajes
    assert chat._imagen_en_historial(mensajes)


def test_cli_confirma_antes_de_guardar_imagen(tmp_path, monkeypatch):
    ruta = tmp_path / "imagen.png"
    ruta.write_bytes(b"\x89PNG\r\n\x1a\nimagen")
    monkeypatch.setattr(chat, "DIRECTORIO_CONVERSACIONES", tmp_path)
    monkeypatch.setattr(chat, "configurar_terminal", lambda: None)
    monkeypatch.setattr(chat, "elegir_agente", lambda _: "agente")
    monkeypatch.setattr(chat, "preparar_herramientas", lambda *args: None)
    monkeypatch.setattr(chat, "_comprobar_proyector", lambda *args: None)
    monkeypatch.setattr(chat, "_catalogo_api", lambda _: {"predeterminado": "proyecto"})
    monkeypatch.setattr(chat, "responder", lambda *args, **kwargs: "listo")
    entradas = iter([f'/imagen "{ruta}"', "describe", "/guardar cancelada", "n",
                     "/guardar aceptada", "s", "/salir"])
    monkeypatch.setattr("builtins.input", lambda *args: next(entradas))
    chat.main()
    assert not (tmp_path / "cancelada.json").exists()
    assert chat._imagen_en_historial(chat.cargar_conversacion("aceptada")["mensajes"])


def test_reintento_conserva_cadena_y_no_repite_herramienta(monkeypatch, capsys):
    llamadas = []

    def leer_archivo(ruta):
        llamadas.append(ruta)
        return {"contenido": "texto privado"}

    contexto = {"archivos": SimpleNamespace(leer_archivo=leer_archivo), "grupo": [], "editar": False}
    monkeypatch.setattr(chat, "_permisos_chat", lambda *_: frozenset({"leer_archivo"}))
    llamada = {"index": 0, "id": "id1", "type": "function",
               "function": {"name": "leer_archivo", "arguments": '{"ruta":"privado.txt"}'}}
    peticiones = []

    def servidor(request):
        peticiones.append(json.loads(request.content))
        if len(peticiones) == 1:
            return httpx.Response(200, text=_flujo([
                {"choices": [{"delta": {"tool_calls": [llamada]}, "finish_reason": "tool_calls"}]}]))
        if len(peticiones) == 2:
            return httpx.Response(503, text="error")
        return httpx.Response(200, text=_flujo([
            {"choices": [{"delta": {"content": "Listo"}, "finish_reason": "stop"}]}]))

    mensajes = [{"role": "user", "content": "lee"}]
    sesion = chat.EstadoSesion(pendiente=True)
    with httpx.Client(transport=httpx.MockTransport(servidor)) as cliente:
        assert chat.responder(cliente, "agente", mensajes, contexto=contexto, sesion=sesion) == ""
        assert [m["role"] for m in mensajes] == ["user", "assistant", "tool"]
        assert chat.responder(cliente, "agente", mensajes, contexto=contexto, sesion=sesion) == "Listo"
    assert llamadas == ["privado.txt"]
    assert peticiones[1]["messages"] == peticiones[2]["messages"]
    salida = capsys.readouterr().out
    assert "[Herramienta] leer_archivo" in salida and "[Resultado]" in salida and "[Tiempo]" in salida
    assert "privado.txt" not in salida and "texto privado" not in salida


def test_entrada_multilinea_no_interpreta_comandos_y_preserva_espacios(monkeypatch):
    monkeypatch.setattr(chat, "configurar_terminal", lambda: None)
    monkeypatch.setattr(chat, "elegir_agente", lambda _: "agente")
    monkeypatch.setattr(chat, "preparar_herramientas", lambda *args: None)
    recibidos = []

    def responder(cliente, agente, mensajes, proyecto, contexto, sesion=None):
        recibidos.append(mensajes[-1]["content"])
        return "listo"

    monkeypatch.setattr(chat, "responder", responder)
    entradas = iter(["/multiline", "  código  ", "/nuevo", "", "    fin", "/fin",
                     "/multiline", "descartar", "/cancelar", "/salir"])
    monkeypatch.setattr("builtins.input", lambda *args: next(entradas))
    chat.main()
    assert recibidos == ["  código  \n/nuevo\n\n    fin"]


def test_estado_usa_metricas_api_y_no_estima_sin_uso(monkeypatch, capsys):
    monkeypatch.setattr(chat, "preparar_herramientas", lambda *args: {})
    sesion = chat.EstadoSesion(resultado="completada", duracion=1.5, velocidad=12.0, tokens=750)

    def servidor(request):
        if request.url.path == "/health":
            return httpx.Response(200, json={"status": "ok"})
        if request.url.path == "/proyectos":
            return httpx.Response(200, json={"proyectos": ["uno"], "predeterminado": "uno"})
        return httpx.Response(200, json={"data": [{"id": "demo", "context_length": 1000}]})

    with httpx.Client(transport=httpx.MockTransport(servidor)) as cliente:
        chat.mostrar_estado(cliente, "demo", None, [{"role": "user", "content": "hola"}], sesion)
        assert "75.0 %" in capsys.readouterr().out
        sesion.tokens = None
        chat.mostrar_estado(cliente, "demo", None, [], sesion)
        salida = capsys.readouterr().out
    assert "Contexto (última inferencia)" in salida and "No disponible" in salida
    assert "Conectada" in salida and "uno" in salida


def test_pensamiento_off_oculta_solo_visualizacion(monkeypatch, capsys):
    sesion = chat.EstadoSesion(pensamiento=False)
    mensajes = [{"role": "user", "content": "hola"}]
    eventos = [{"choices": [{"delta": {"reasoning_content": "razón privada"}}]},
               {"choices": [{"delta": {"content": "respuesta"}, "finish_reason": "stop"}]}]
    with httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(200, text=_flujo(eventos)))) as cliente:
        texto, razon, llamadas, motivo, fallo, interrumpido = chat._respuesta_stream(
            cliente, "agente", mensajes, sesion=sesion)
    assert (texto, razon, llamadas, motivo, fallo, interrumpido) == (
        "respuesta", "razón privada", [], "stop", False, False)
    salida = capsys.readouterr().out
    assert "respuesta" in salida and "razón privada" not in salida and "[pensando]" not in salida


def test_seguimiento_separa_razonamiento_y_muestra_causa_segura(capsys):
    eventos = [
        {"choices": [{"delta": {"reasoning_content": "Voy a buscar"}}]},
        {"seguimiento_herramienta": {"evento": "inicio", "nombre": "buscar_codigo"}},
        {"seguimiento_herramienta": {"evento": "fin", "nombre": "buscar_codigo",
                                     "resumen": "Proyecto inválido o no configurado.",
                                     "error": True, "duracion": 0.01}},
        {"choices": [{"delta": {"reasoning_content": "Debo corregir"}}]},
        {"choices": [{"delta": {"content": "Listo"}, "finish_reason": "stop"}]},
    ]
    with httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(200, text=_flujo(eventos)))) as cliente:
        assert chat.responder(cliente, "agente", [{"role": "user", "content": "hola"}]) == "Listo"
    salida = capsys.readouterr().out
    assert "Voy a buscar\n[Herramienta] buscar_codigo" in salida
    assert "[Resultado] Proyecto inválido o no configurado." in salida
    assert salida.count("[pensando]") == 2
    assert "[Tiempo] 0.01 s\n[pensando]" in salida


@pytest.mark.parametrize("nombre", ["../fuera", r"C:\fuera", "x/y", "CON", "aux", ""])
def test_guardado_rechaza_nombres_peligrosos(nombre):
    with pytest.raises(ValueError):
        chat._ruta_conversacion(nombre)


def test_guardar_cargar_valida_cadenas_credenciales_y_json(tmp_path, monkeypatch):
    monkeypatch.setattr(chat, "DIRECTORIO_CONVERSACIONES", tmp_path / "conversaciones")
    sesion = chat.EstadoSesion(pendiente=True)
    historial = [
        {"role": "user", "content": "Resumen compacto"},
        {"role": "assistant", "content": "Listo"},
        {"role": "user", "content": "Continúa"},
        {"role": "assistant", "content": None, "reasoning_content": "analizo", "tool_calls": [
            {"id": "uno", "type": "function", "function": {"name": "leer_archivo", "arguments": '{"ruta":"a"}'}}]},
        {"role": "tool", "tool_call_id": "uno", "content": "resultado"},
    ]
    chat.guardar_conversacion("sesion", "demo", "uno", historial, sesion)
    datos = chat.cargar_conversacion("sesion")
    assert datos["mensajes"] == historial and datos["pendiente"] is True
    assert datos["agente"] == "demo" and datos["proyecto"] == "uno"
    with pytest.raises(ValueError, match="credenciales"):
        chat.guardar_conversacion("secreto", "demo", None, [
            {"role": "user", "content": "API_KEY=secreto"}, {"role": "assistant", "content": "ok"}],
            chat.EstadoSesion())
    datos["mensajes"].pop()
    ruta = chat.DIRECTORIO_CONVERSACIONES / "sesion.json"
    ruta.write_text(json.dumps(datos), encoding="utf-8")
    with pytest.raises(ValueError, match="incompleta"):
        chat.cargar_conversacion("sesion")
    ruta.write_text("{", encoding="utf-8")
    with pytest.raises(ValueError, match="JSON válido"):
        chat.cargar_conversacion("sesion")


def test_guardar_y_cargar_reemplaza_historial_sin_duplicar(monkeypatch, tmp_path):
    monkeypatch.setattr(chat, "DIRECTORIO_CONVERSACIONES", tmp_path / "conversaciones")
    monkeypatch.setattr(chat, "configurar_terminal", lambda: None)
    monkeypatch.setattr(chat, "elegir_agente", lambda _: "demo")
    monkeypatch.setattr(chat, "preparar_herramientas", lambda *args: None)
    historial = []

    def responder(cliente, agente, mensajes, proyecto, contexto, sesion=None):
        historial.append((proyecto, [m["content"] for m in mensajes]))
        return "respuesta"

    monkeypatch.setattr(chat, "responder", responder)

    def servidor(request):
        if request.url.path == "/proyectos":
            return httpx.Response(200, json={"proyectos": ["uno"], "predeterminado": "uno"})
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"data": [{"id": "demo"}]})
        return httpx.Response(200, json={"id": "demo"})

    cliente = httpx.Client(transport=httpx.MockTransport(servidor))
    monkeypatch.setattr(chat.httpx, "Client", lambda **kwargs: cliente)
    entradas = iter(["hola", "/guardar guardada", "/nuevo", "/cargar guardada", "s", "sigue", "/salir"])
    monkeypatch.setattr("builtins.input", lambda *args: next(entradas))
    chat.main()
    assert historial == [(None, ["hola"]), ("uno", ["hola", "respuesta", "sigue"])]


def test_fallo_al_preparar_no_pierde_mensaje_y_nuevo_lo_descarta(monkeypatch):
    monkeypatch.setattr(chat, "configurar_terminal", lambda: None)
    monkeypatch.setattr(chat, "elegir_agente", lambda _: "demo")
    intentos = []

    def preparar(*args):
        intentos.append(True)
        if len(intentos) == 1:
            raise httpx.ConnectError("desconectada")
        return None

    recibidos = []
    monkeypatch.setattr(chat, "preparar_herramientas", preparar)
    monkeypatch.setattr(chat, "responder", lambda cliente, agente, mensajes, proyecto, contexto, sesion=None:
                        recibidos.append([m["content"] for m in mensajes]) or "respuesta")
    entradas = iter(["pendiente", "/reintentar", "fallará", "/nuevo", "nuevo", "/salir"])
    monkeypatch.setattr("builtins.input", lambda *args: next(entradas))
    chat.main()
    assert recibidos == [["pendiente"], ["pendiente", "respuesta", "fallará"], ["nuevo"]]


def test_tool_interrumpida_deja_resultados_consistentes(monkeypatch):
    monkeypatch.setattr(chat, "_permisos_chat", lambda *_: frozenset({"leer_archivo"}))
    llamadas = []

    def leer_archivo(ruta):
        llamadas.append(ruta)
        raise KeyboardInterrupt

    contexto = {"archivos": SimpleNamespace(leer_archivo=leer_archivo), "grupo": [], "editar": False}
    fragmentos = [{"index": n, "id": f"id{n}", "type": "function",
                   "function": {"name": "leer_archivo", "arguments": json.dumps({"ruta": f"{n}.txt"})}}
                  for n in range(2)]
    datos = _flujo([{"choices": [{"delta": {"tool_calls": fragmentos}, "finish_reason": "tool_calls"}]}])
    mensajes = [{"role": "user", "content": "lee"}]
    sesion = chat.EstadoSesion(pendiente=True)
    with httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(200, text=datos))) as cliente:
        assert chat.responder(cliente, "demo", mensajes, contexto=contexto, sesion=sesion) == ""
    assert sesion.resultado == "interrumpida durante herramienta"
    assert llamadas == ["0.txt"]
    assert [m["role"] for m in mensajes] == ["user", "assistant", "tool", "tool"]
    assert [m["tool_call_id"] for m in mensajes[-2:]] == ["id0", "id1"]


def test_stream_recoge_metricas_solo_de_la_api():
    datos = _flujo([
        {"choices": [{"delta": {"content": "hola"}, "finish_reason": "stop"}],
         "timings": {"predicted_per_second": 42.0}},
        {"choices": [], "usage": {"total_tokens": 750}},
    ])
    peticiones = []

    def servidor(request):
        peticiones.append(json.loads(request.content))
        return httpx.Response(200, text=datos)

    sesion = chat.EstadoSesion()
    with httpx.Client(transport=httpx.MockTransport(servidor)) as cliente:
        assert chat.responder(cliente, "demo", [{"role": "user", "content": "hola"}], sesion=sesion) == "hola"
    assert sesion.tokens == 750 and sesion.velocidad == 42.0 and sesion.resultado == "completada"
    assert peticiones[0]["stream_options"] == {"include_usage": True}


def test_stream_markdown_agrupa_y_vuelca_final_sin_color(monkeypatch):
    salida = io.StringIO()
    monkeypatch.setattr(chat, "console", Console(file=salida, force_terminal=True, no_color=True, width=80))
    markdown = Mock(wraps=chat.Markdown)
    monkeypatch.setattr(chat, "Markdown", markdown)
    pantalla = chat.Pantalla()
    for fragmento in ("```python\n", "a", " = ", "1", "\n```", "\nfinal"):
        pantalla.escribir(fragmento)
    pantalla.detener()
    assert 1 <= markdown.call_count <= 3
    assert "final" in salida.getvalue() and "a = 1" in salida.getvalue()
    assert "\033[31m" not in salida.getvalue()


def test_stream_markdown_actualiza_aun_si_dejan_de_llegar_fragmentos(monkeypatch):
    salida = io.StringIO()
    monkeypatch.setattr(chat, "console", Console(file=salida, force_terminal=True, width=80))
    pantalla = chat.Pantalla()
    try:
        pantalla.escribir("primero ")
        pantalla.escribir("después")
        time.sleep(0.3)
        assert "después" in salida.getvalue()
    finally:
        pantalla.detener()


def test_guardado_y_carga_conservan_historial_compactado(monkeypatch, tmp_path):
    monkeypatch.setattr(chat, "DIRECTORIO_CONVERSACIONES", tmp_path / "conversaciones")
    monkeypatch.setattr(chat, "configurar_terminal", lambda: None)
    monkeypatch.setattr(chat, "elegir_agente", lambda _: "demo")
    monkeypatch.setattr(chat, "preparar_herramientas", lambda *args: None)
    peticiones = []
    compactado = [{"role": "user", "content": "Resumen: primer objetivo"},
                  {"role": "user", "content": "continuar"}]

    def servidor(request):
        if request.url.path == "/proyectos":
            return httpx.Response(200, json={"proyectos": ["uno"], "predeterminado": "uno"})
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"data": [{"id": "demo"}]})
        if request.url.path.startswith("/agents/"):
            return httpx.Response(200, json={"id": "demo"})
        peticiones.append(json.loads(request.content))
        eventos = []
        if len(peticiones) == 2:
            eventos.append({"contexto_compactado": {"messages": compactado}})
        eventos.append({"choices": [{"delta": {"content": "listo"}, "finish_reason": "stop"}]})
        return httpx.Response(200, text=_flujo(eventos))

    cliente = httpx.Client(transport=httpx.MockTransport(servidor))
    monkeypatch.setattr(chat.httpx, "Client", lambda **kwargs: cliente)
    entradas = iter(["original antiguo", "continuar", "/guardar guardada", "/nuevo",
                     "/cargar guardada", "s", "siguiente", "/salir"])
    monkeypatch.setattr("builtins.input", lambda *args: next(entradas))
    chat.main()
    assert peticiones[-1]["messages"] == [
        *compactado, {"role": "assistant", "content": "listo"}, {"role": "user", "content": "siguiente"}]
    assert "original antiguo" not in json.dumps(peticiones[-1])


def test_pensamiento_comando_se_mantiene_entre_nuevo(monkeypatch, capsys):
    monkeypatch.setattr(chat, "configurar_terminal", lambda: None)
    monkeypatch.setattr(chat, "elegir_agente", lambda _: "demo")
    monkeypatch.setattr(chat, "preparar_herramientas", lambda *args: None)
    observado = []
    monkeypatch.setattr(chat, "responder", lambda cliente, agente, mensajes, proyecto, contexto, sesion=None:
                        observado.append(sesion.pensamiento) or "listo")
    entradas = iter(["/pensamiento off", "uno", "/nuevo", "dos", "/pensamiento on", "tres", "/salir"])
    monkeypatch.setattr("builtins.input", lambda *args: next(entradas))
    chat.main()
    assert observado == [False, False, True]


def test_cambio_agente_y_proyecto_limpian_historial_y_pendiente(monkeypatch):
    monkeypatch.setattr(chat, "configurar_terminal", lambda: None)
    agentes = iter(["uno", "dos"])
    monkeypatch.setattr(chat, "elegir_agente", lambda _: next(agentes))
    monkeypatch.setattr(chat, "elegir_proyecto", lambda cliente, nombre=None: "proyecto")
    monkeypatch.setattr(chat, "preparar_herramientas", lambda *args: None)
    recibidos = []

    def responder(cliente, agente, mensajes, proyecto, contexto, sesion=None):
        recibidos.append((agente, proyecto, [m["content"] for m in mensajes]))
        return "" if len(recibidos) == 1 else "ok"

    monkeypatch.setattr(chat, "responder", responder)
    entradas = iter(["fallido", "/agente", "segundo", "/proyecto", "tercero", "/salir"])
    monkeypatch.setattr("builtins.input", lambda *args: next(entradas))
    chat.main()
    assert recibidos == [
        ("uno", None, ["fallido"]),
        ("dos", None, ["segundo"]),
        ("dos", "proyecto", ["tercero"]),
    ]


def test_carga_invalida_no_reemplaza_sesion_actual(monkeypatch, tmp_path):
    monkeypatch.setattr(chat, "DIRECTORIO_CONVERSACIONES", tmp_path)
    (tmp_path / "rota.json").write_text('{"mensajes":[', encoding="utf-8")
    monkeypatch.setattr(chat, "configurar_terminal", lambda: None)
    monkeypatch.setattr(chat, "elegir_agente", lambda _: "demo")
    monkeypatch.setattr(chat, "preparar_herramientas", lambda *args: None)
    recibidos = []
    monkeypatch.setattr(chat, "responder", lambda cliente, agente, mensajes, proyecto, contexto, sesion=None:
                        recibidos.append([m["content"] for m in mensajes]) or "respuesta")
    entradas = iter(["primero", "/cargar rota", "segundo", "/salir"])
    monkeypatch.setattr("builtins.input", lambda *args: next(entradas))
    chat.main()
    assert recibidos[-1] == ["primero", "respuesta", "segundo"]


def test_llamada_incompleta_no_entra_al_historial(monkeypatch):
    monkeypatch.setattr(chat, "_permisos_chat", lambda *_: frozenset({"leer_archivo"}))
    contexto = {"archivos": SimpleNamespace(leer_archivo=Mock()), "grupo": [], "editar": False}
    fragmento = {"index": 0, "id": "id", "type": "function",
                 "function": {"name": "leer_archivo", "arguments": '{"ruta":'}}
    datos = _flujo([{"choices": [{"delta": {"tool_calls": [fragmento]}, "finish_reason": "tool_calls"}]}])
    mensajes = [{"role": "user", "content": "lee"}]
    sesion = chat.EstadoSesion(pendiente=True)
    with httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(200, text=datos))) as cliente:
        assert chat.responder(cliente, "demo", mensajes, contexto=contexto, sesion=sesion) == ""
    assert sesion.resultado == "error de herramienta"
    assert mensajes == [{"role": "user", "content": "lee"}]
    contexto["archivos"].leer_archivo.assert_not_called()


def test_guardado_rechaza_secretos_del_entorno_y_token_json(monkeypatch, tmp_path):
    monkeypatch.setattr(chat, "DIRECTORIO_CONVERSACIONES", tmp_path)
    monkeypatch.setenv("PRUEBA_API_TOKEN", "valor-super-privado")
    for contenido in ("valor-super-privado", '{"token":"valor_secreto"}', "ghp_abcdefgh1234567890"):
        mensajes = [{"role": "user", "content": contenido}, {"role": "assistant", "content": "listo"}]
        with pytest.raises(ValueError, match="credenciales"):
            chat.guardar_conversacion("prueba", "demo", None, mensajes, chat.EstadoSesion())
    assert not (tmp_path / "prueba.json").exists()


def test_turno_pendiente_guardado_se_puede_reintentar_sin_repetir_tool(monkeypatch, tmp_path):
    monkeypatch.setattr(chat, "DIRECTORIO_CONVERSACIONES", tmp_path)
    monkeypatch.setattr(chat, "_permisos_chat", lambda *_: frozenset({"leer_archivo"}))
    historial = [
        {"role": "user", "content": "lee"},
        {"role": "assistant", "content": None, "tool_calls": [
            {"id": "id", "type": "function", "function": {"name": "leer_archivo", "arguments": '{"ruta":"a"}'}}]},
        {"role": "tool", "tool_call_id": "id", "content": "leído"},
    ]
    chat.guardar_conversacion("pendiente", "demo", "uno", historial, chat.EstadoSesion(pendiente=True))
    guardada = chat.cargar_conversacion("pendiente")
    metodo = Mock()
    contexto = {"archivos": SimpleNamespace(leer_archivo=metodo), "grupo": [], "editar": False}
    peticiones = []

    def servidor(request):
        peticiones.append(json.loads(request.content))
        return httpx.Response(200, text=_flujo([
            {"choices": [{"delta": {"content": "listo"}, "finish_reason": "stop"}]}]))

    with httpx.Client(transport=httpx.MockTransport(servidor)) as cliente:
        assert chat.responder(cliente, "demo", guardada["mensajes"], "uno", contexto) == "listo"
    assert peticiones[0]["messages"] == historial
    metodo.assert_not_called()


def test_error_local_se_informa_sin_mostrar_ruta_ni_argumentos(monkeypatch, capsys):
    monkeypatch.setattr(chat, "_permisos_chat", lambda *_: frozenset({"leer_archivo"}))
    contexto = {"archivos": SimpleNamespace(leer_archivo=Mock(side_effect=ValueError("ruta muy-privada"))),
                "grupo": [], "editar": False}
    llamada = {"index": 0, "id": "id", "type": "function",
               "function": {"name": "leer_archivo", "arguments": '{"ruta":"muy-privada"}'}}
    respuestas = iter([
        _flujo([{"choices": [{"delta": {"tool_calls": [llamada]}, "finish_reason": "tool_calls"}]}]),
        _flujo([{"choices": [{"delta": {"content": "No pude leer."}, "finish_reason": "stop"}]}]),
    ])
    sesion = chat.EstadoSesion()
    with httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(200, text=next(respuestas)))) as cliente:
        assert chat.responder(cliente, "demo", [{"role": "user", "content": "lee"}],
                              contexto=contexto, sesion=sesion) == "No pude leer."
    salida = capsys.readouterr().out
    assert "Error en leer_archivo" in salida and "[Resultado] Error" in salida
    assert "muy-privada" not in salida
    assert sesion.resultado == "completada con error de herramienta"


def test_reintento_mantiene_detector_de_llamadas_repetidas(monkeypatch):
    monkeypatch.setattr(chat, "_permisos_chat", lambda *_: frozenset({"leer_archivo"}))
    metodo = Mock(return_value={"contenido": "no debe ejecutarse"})
    contexto = {"archivos": SimpleNamespace(leer_archivo=metodo), "grupo": [], "editar": False}
    historial = [
        {"role": "user", "content": "lee"},
        {"role": "assistant", "tool_calls": [{"id": "anterior", "type": "function",
         "function": {"name": "leer_archivo", "arguments": '{"ruta":"a"}'}}]},
        {"role": "tool", "tool_call_id": "anterior", "content": "resultado anterior"},
    ]
    llamada = {"index": 0, "id": "nueva", "type": "function",
               "function": {"name": "leer_archivo", "arguments": '{"ruta":"a"}'}}
    respuestas = iter([
        _flujo([{"choices": [{"delta": {"tool_calls": [llamada]}, "finish_reason": "tool_calls"}]}]),
        _flujo([{"choices": [{"delta": {"content": "listo"}, "finish_reason": "stop"}]}]),
    ])
    with httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(200, text=next(respuestas)))) as cliente:
        assert chat.responder(cliente, "demo", historial, contexto=contexto) == "listo"
    metodo.assert_not_called()
    assert "Ya hiciste esta llamada" in historial[-1]["content"]
