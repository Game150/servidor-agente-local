import asyncio
import json
import os
import subprocess
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
from starlette.requests import Request

import chat
from app import main
from app.servicios import herramientas_chat
from app.servicios.herramientas_chat import HerramientasProyecto, herramientas_permitidas
from app.servicios.proyectos import CatalogoProyectos
from app.servicios.registro_agentes import _validar_agente


def crear_pdf(ruta, textos):
    escritor = PdfWriter()
    for texto in textos:
        pagina = escritor.add_blank_page(width=200, height=200)
        if texto is not None:
            pagina[NameObject("/Resources")] = DictionaryObject({
                NameObject("/Font"): DictionaryObject({
                    NameObject("/F1"): DictionaryObject({
                        NameObject("/Type"): NameObject("/Font"),
                        NameObject("/Subtype"): NameObject("/Type1"),
                        NameObject("/BaseFont"): NameObject("/Helvetica"),
                    }),
                }),
            })
            flujo = DecodedStreamObject()
            instrucciones = ") Tj T* (".join(texto.split("\n"))
            flujo.set_data(f"BT /F1 12 Tf 14 TL 10 100 Td ({instrucciones}) Tj ET".encode("ascii"))
            pagina[NameObject("/Contents")] = escritor._add_object(flujo)
    with ruta.open("wb") as archivo:
        escritor.write(archivo)


def test_leer_pdf_por_pagina_sin_indice(tmp_path):
    crear_pdf(tmp_path / "documento.pdf", ["Primera pagina", "Segunda pagina"])
    herramientas = HerramientasProyecto(tmp_path)
    assert "documento.pdf" in herramientas.listar_archivos()["archivos"]
    primera = herramientas.leer_archivo("documento.pdf")
    segunda = herramientas.leer_archivo("documento.pdf", pagina=2)
    assert primera["contenido"].strip() == "Primera pagina"
    assert primera["total_paginas"] == 2 and primera["pagina"] == 1
    assert primera["siguiente_pagina"] == 2 and segunda["siguiente_pagina"] is None
    assert primera["total_lineas_pagina"] == 1
    assert segunda["contenido"].strip() == "Segunda pagina"
    with pytest.raises(ValueError, match="2 páginas"):
        herramientas.leer_archivo("documento.pdf", pagina=3)
    resultado = herramientas.leer_archivo("documento.pdf", inicio=1, fin=10)
    assert resultado["contenido"] == "Primera pagina"
    assert (resultado["inicio"], resultado["fin"], resultado["pagina"]) == (1, 1, 1)


def test_pdf_lineas_y_continuacion_por_pagina(tmp_path, monkeypatch):
    crear_pdf(tmp_path / "documento.pdf", ["Primera pagina", "Segunda pagina"])
    herramientas = HerramientasProyecto(tmp_path)
    monkeypatch.setattr(herramientas_chat, "MAX_SALIDA", 5)
    primero = herramientas.leer_archivo("documento.pdf", inicio=1, fin=10, pagina=2)
    segundo = herramientas.leer_archivo("documento.pdf", inicio=1, fin=10, pagina=2,
                                        desplazamiento=primero["siguiente_desplazamiento"])
    tercero = herramientas.leer_archivo("documento.pdf", inicio=1, fin=10, pagina=2,
                                        desplazamiento=segundo["siguiente_desplazamiento"])
    assert primero["contenido"] + segundo["contenido"] + tercero["contenido"] == "Segunda pagina"
    assert segundo["truncado"] and not tercero["truncado"]
    with pytest.raises(ValueError, match=r"página 1 tiene 1 línea\(s\).*pagina=2 e inicio=1"):
        herramientas.leer_archivo("documento.pdf", inicio=2, fin=10, pagina=1)
    with pytest.raises(ValueError, match=r"página 2 tiene 1 línea\(s\).*última página"):
        herramientas.leer_archivo("documento.pdf", inicio=2, fin=10, pagina=2)
    with pytest.raises(ValueError, match="200 líneas"):
        herramientas.leer_archivo("documento.pdf", inicio=1, fin=201)


def test_pdf_selecciona_lineas_en_la_pagina_elegida(tmp_path):
    crear_pdf(tmp_path / "documento.pdf", ["Otra pagina", "Linea uno\nLinea dos\nLinea tres"])
    resultado = HerramientasProyecto(tmp_path).leer_archivo("documento.pdf", inicio=2, fin=3, pagina=2)
    assert resultado["contenido"] == "Linea dos\nLinea tres"
    assert (resultado["inicio"], resultado["fin"], resultado["pagina"]) == (2, 3, 2)


def test_pdf_truncado_continuable_y_pagina_sin_texto(tmp_path, monkeypatch):
    crear_pdf(tmp_path / "documento.pdf", ["ABCDEFGHIJ", None])
    monkeypatch.setattr(herramientas_chat, "MAX_SALIDA", 5)
    herramientas = HerramientasProyecto(tmp_path)
    primero = herramientas.leer_archivo("documento.pdf")
    segundo = herramientas.leer_archivo("documento.pdf", desplazamiento=primero["siguiente_desplazamiento"])
    assert primero["contenido"] + segundo["contenido"] == "ABCDEFGHIJ"
    assert primero["truncado"] and not segundo["truncado"]
    assert "OCR" in herramientas.leer_archivo("documento.pdf", pagina=2)["aviso"]


def test_pdf_cifrado_invalido_y_ruta_fuera(tmp_path):
    escritor = PdfWriter()
    escritor.add_blank_page(width=200, height=200)
    escritor.encrypt("clave")
    with (tmp_path / "cifrado.pdf").open("wb") as archivo:
        escritor.write(archivo)
    (tmp_path / "invalido.pdf").write_bytes(b"no es un PDF")
    herramientas = HerramientasProyecto(tmp_path)
    with pytest.raises(ValueError, match="cifrado"):
        herramientas.leer_archivo("cifrado.pdf")
    with pytest.raises(ValueError, match="No se pudo leer el PDF"):
        herramientas.leer_archivo("invalido.pdf")
    with pytest.raises(ValueError, match="Ruta no permitida"):
        herramientas.leer_archivo(r"..\fuera.pdf")


def test_leer_archivo_texto_por_defecto(tmp_path):
    (tmp_path / "uno.txt").write_text("primera\nsegunda\n", encoding="utf-8")
    assert HerramientasProyecto(tmp_path).leer_archivo("uno.txt")["contenido"] == "primera\nsegunda"


def test_lectura_y_busqueda_limitadas_al_proyecto(tmp_path):
    (tmp_path / "codigo.py").write_text("uno\nHola mundo\ntres\n", encoding="utf-8")
    (tmp_path / ".env").write_text("clave=secreto", encoding="utf-8")
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "config").write_text("privado", encoding="utf-8")
    archivos = HerramientasProyecto(tmp_path)
    assert archivos.listar_archivos()["archivos"] == ["codigo.py"]
    assert archivos.buscar_texto("hola")["coincidencias"] == [
        {"ruta": "codigo.py", "linea": 2, "texto": "Hola mundo"}
    ]
    assert archivos.leer_archivo("codigo.py", 2, 3)["contenido"] == "Hola mundo\ntres"
    for ruta in (r"..\secreto", ".env", r".git\config", str(tmp_path / "codigo.py")):
        with pytest.raises(ValueError):
            archivos.leer_archivo(ruta, 1, 1)


def test_enlaces_fuera_del_proyecto_se_rechazan(tmp_path):
    proyecto = tmp_path / "proyecto"
    proyecto.mkdir()
    secreto = tmp_path / "fuera.txt"
    secreto.write_text("privado", encoding="utf-8")
    try:
        (proyecto / "enlace.txt").symlink_to(secreto)
    except OSError:
        pytest.skip("El sistema no permite crear enlaces simbólicos.")
    archivos = HerramientasProyecto(proyecto)
    assert archivos.listar_archivos()["archivos"] == []
    with pytest.raises(ValueError, match="enlaces"):
        archivos.leer_archivo("enlace.txt", 1, 1)


@pytest.mark.skipif(os.name != "nt", reason="Los puntos de unión son específicos de Windows.")
def test_punto_de_union_fuera_del_proyecto_se_rechaza(tmp_path):
    proyecto = tmp_path / "proyecto"
    proyecto.mkdir()
    exterior = tmp_path / "exterior"
    exterior.mkdir()
    (exterior / "privado.txt").write_text("privado", encoding="utf-8")
    enlace = proyecto / "union"
    entorno = {**os.environ, "PRUEBA_ORIGEN": str(exterior), "PRUEBA_ENLACE": str(enlace)}
    resultado = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command",
         "New-Item -ItemType Junction -Path $env:PRUEBA_ENLACE -Target $env:PRUEBA_ORIGEN -ErrorAction Stop | Out-Null"],
        env=entorno, capture_output=True, text=True, timeout=15,
    )
    if resultado.returncode:
        pytest.skip(f"No se pudo crear el punto de unión: {resultado.stderr}")
    try:
        herramientas = HerramientasProyecto(proyecto)
        assert herramientas.listar_archivos()["archivos"] == []
        with pytest.raises(ValueError, match="puntos de unión"):
            herramientas.leer_archivo(r"union\privado.txt", 1, 1)
    finally:
        enlace.rmdir()


def test_archivo_con_enlace_fisico_no_se_lee(tmp_path):
    proyecto = tmp_path / "proyecto"
    proyecto.mkdir()
    secreto = tmp_path / "secreto.txt"
    secreto.write_text("privado", encoding="utf-8")
    try:
        os.link(secreto, proyecto / "enlace.txt")
    except OSError:
        pytest.skip("El sistema no permite crear enlaces físicos.")
    with pytest.raises(ValueError, match="enlaces físicos"):
        HerramientasProyecto(proyecto).leer_archivo("enlace.txt", 1, 1)


def test_limite_de_busqueda_indica_truncamiento(tmp_path, monkeypatch):
    (tmp_path / "uno.txt").write_text("123456789", encoding="utf-8")
    monkeypatch.setattr(herramientas_chat, "MAX_BUSQUEDA", 5)
    resultado = HerramientasProyecto(tmp_path).buscar_texto("ausente")
    assert resultado["truncado"]


def test_edicion_requiere_confirmacion_y_no_pisa_cambios(tmp_path):
    archivo = tmp_path / "codigo.py"
    archivo.write_bytes(b"uno\r\ndos\r\n")
    herramientas = HerramientasProyecto(tmp_path)
    rechazado = herramientas.editar_archivo("codigo.py", "dos", "tres", lambda ruta, diff: False)
    assert rechazado["editado"] is False
    assert archivo.read_bytes() == b"uno\r\ndos\r\n"

    def cambio_externo(ruta, diff):
        archivo.write_bytes(b"cambio externo\r\n")
        return True

    with pytest.raises(ValueError, match="cambió"):
        herramientas.editar_archivo("codigo.py", "dos", "tres", cambio_externo)
    assert archivo.read_bytes() == b"cambio externo\r\n"
    assert herramientas.editar_archivo("codigo.py", "externo", "confirmado", lambda ruta, diff: True)["editado"]
    assert archivo.read_bytes() == b"cambio confirmado\r\n"
    archivo.write_bytes(b"primera\r\nsegunda\r\n")
    herramientas.editar_archivo("codigo.py", "primera\nsegunda", "cambiada\nfinal", lambda ruta, diff: True)
    assert archivo.read_bytes() == b"cambiada\r\nfinal\r\n"


def test_solo_skills_y_agentes_autorizados_pueden_editar():
    lectura = {"revisar": {"modo": "lectura", "herramientas_chat": ["leer_archivo", "editar_archivo"]}}
    escritura = {"depurar": {"modo": "escritura", "herramientas_chat": ["leer_archivo", "editar_archivo"]}}
    assert "editar_archivo" not in herramientas_permitidas(lectura, True)
    assert "editar_archivo" not in herramientas_permitidas(escritura, False)
    assert "editar_archivo" in herramientas_permitidas(escritura, True)
    datos = {"id": "trabajo", "nombre": "Trabajo", "descripcion": "Trabajo", "modelo": "modelo",
             "perfil_prompt": "trabajo", "editar_archivos": True}
    with pytest.raises(ValueError, match="solo puede habilitarse"):
        _validar_agente(datos, "trabajo.yaml")


def test_solo_el_chat_expone_herramientas_externas(monkeypatch):
    monkeypatch.setattr(main, "SKILLS_TOOL_FILTER_ENABLED", True)
    skill = {"modo": "lectura", "herramientas": [], "herramientas_chat": ["leer_archivo"]}
    normales = {}
    main._agregar_herramienta_busqueda(normales, {"revisar": skill}, False)
    assert "tools" not in normales
    locales = herramientas_permitidas({"revisar": skill}, False)
    payload = {"tool_choice": "required"}
    main._agregar_herramienta_busqueda(payload, {"revisar": skill}, False, None, locales)
    assert [t["function"]["name"] for t in payload["tools"]] == ["leer_archivo"]
    assert payload["tool_choice"] == "required"
    llamada = {"function": {"name": "leer_archivo"}}
    assert main._es_herramienta_interna(llamada, {"revisar": skill}, False)
    assert not main._es_herramienta_interna(llamada, {"revisar": skill}, False, locales)


def test_endpoint_stream_entrega_llamada_local_sin_ejecutarla(monkeypatch):
    async def verificar():
        peticiones = []
        llamada = {"index": 0, "id": "id-1", "type": "function", "function": {
            "name": "leer_archivo", "arguments": '{"ruta":"uno.txt","inicio":1,"fin":1}'
        }}
        eventos = [
            {"choices": [{"index": 0, "delta": {"tool_calls": [llamada]}, "finish_reason": None}]},
            {"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]},
        ]
        cuerpo = "".join("data: " + json.dumps(evento) + "\n\n" for evento in eventos) + "data: [DONE]\n\n"

        def motor(request):
            peticiones.append(json.loads(request.content))
            return httpx.Response(200, text=cuerpo)

        agente = {"id": "demo", "modelo": "demo", "parametros": {}, "skills": "desarrollo",
                  "editar_archivos": False, "motor": {"ctx_size": 8192, "parallel": 1}}
        skill = {"modo": "lectura", "herramientas": [], "herramientas_chat": ["leer_archivo"]}
        solicitud = {"model": "demo", "messages": [{"role": "user", "content": "lee"}],
                     "stream": True, "herramientas_chat": True}
        async with httpx.AsyncClient(transport=httpx.MockTransport(motor)) as cliente:
            monkeypatch.setattr(main.app.state, "http", cliente, raising=False)
            request = Request({"type": "http", "app": main.app, "headers": []})
            with (
                patch.object(main, "_agente_o_error", return_value=agente),
                patch.object(main, "_preparar_skills", return_value={"leer": skill}),
                patch.object(main, "construir_payload", side_effect=lambda a, s: {
                    **s, "messages": [{"role": "system", "content": ""}, *s["messages"]]
                }),
                patch.object(main, "_preparar_motor", new=AsyncMock()),
                patch.object(main.coordinador, "liberar", new=AsyncMock()),
            ):
                respuesta = await main.completar_chat(request, solicitud)
                salida = b"".join([x async for x in respuesta.body_iterator])
        assert b"leer_archivo" in salida and b"tool_calls" in salida
        assert "herramientas_chat" not in peticiones[0]
        assert [x["function"]["name"] for x in peticiones[0]["tools"]] == ["leer_archivo"]
        assert len(peticiones) == 1
    asyncio.run(verificar())


def test_chat_ejecuta_llamada_fragmentada_y_reenvia_resultado(tmp_path, monkeypatch):
    (tmp_path / "uno.txt").write_text("contenido\n", encoding="utf-8")
    contexto = {"archivos": HerramientasProyecto(tmp_path), "grupo": [], "editar": False}
    peticiones = []
    fragmentos = [
        {"choices": [{"delta": {"tool_calls": [
            {"index": 0, "id": "id1", "type": "function",
             "function": {"name": "leer_", "arguments": '{"ruta":"uno.txt",'}}
        ]}}]},
        {"choices": [{"delta": {"tool_calls": [
            {"index": 0, "function": {"name": "archivo", "arguments": '"inicio":1,"fin":1}'}}
        ]}}]},
        {"choices": [{"delta": {}, "finish_reason": "tool_calls"}]},
    ]

    def flujo(eventos):
        return "".join("data: " + json.dumps(evento) + "\n\n" for evento in eventos) + "data: [DONE]\n\n"

    def servidor(request):
        peticiones.append(json.loads(request.content))
        if len(peticiones) == 1:
            return httpx.Response(200, text=flujo(fragmentos))
        return httpx.Response(200, text=flujo([
            {"choices": [{"delta": {"content": "Terminado."}, "finish_reason": "stop"}]}
        ]))

    mensajes = [{"role": "user", "content": "lee uno.txt"}]
    with httpx.Client(transport=httpx.MockTransport(servidor)) as cliente:
        assert chat.responder(cliente, "agente", mensajes, contexto=contexto) == "Terminado."
    assert peticiones[0]["herramientas_chat"] is True
    respuesta = json.loads(peticiones[1]["messages"][-1]["content"])
    assert respuesta["resultado"]["contenido"] == "contenido"
    assert mensajes[-2]["tool_calls"][0]["function"]["name"] == "leer_archivo"
    assert mensajes[-1]["role"] == "tool"


def test_chat_lee_pdf_sin_pedir_lineas_ni_indice(tmp_path):
    crear_pdf(tmp_path / "documento.pdf", ["Contenido del documento"])
    contexto = {"archivos": HerramientasProyecto(tmp_path), "grupo": [], "editar": False}
    peticiones = []
    llamada = {"index": 0, "id": "id-pdf", "type": "function", "function": {
        "name": "leer_archivo", "arguments": '{"ruta":"documento.pdf","inicio":1,"fin":10}'
    }}

    def servidor(request):
        peticiones.append(json.loads(request.content))
        if len(peticiones) == 1:
            eventos = [
                {"choices": [{"delta": {"tool_calls": [llamada]}}]},
                {"choices": [{"delta": {}, "finish_reason": "tool_calls"}]},
            ]
        else:
            eventos = [{"choices": [{"delta": {"content": "Documento leído."}, "finish_reason": "stop"}]}]
        datos = "".join("data: " + json.dumps(evento) + "\n\n" for evento in eventos) + "data: [DONE]\n\n"
        return httpx.Response(200, text=datos)

    with httpx.Client(transport=httpx.MockTransport(servidor)) as cliente:
        assert chat.responder(cliente, "trabajo", [{"role": "user", "content": "lee el PDF"}],
                              contexto=contexto) == "Documento leído."
    resultado = json.loads(peticiones[1]["messages"][-1]["content"])["resultado"]
    assert resultado["contenido"].strip() == "Contenido del documento"


def test_chat_rechaza_edicion_no_autorizada(tmp_path, monkeypatch):
    archivo = tmp_path / "uno.txt"
    archivo.write_text("original", encoding="utf-8")
    contexto = {"archivos": HerramientasProyecto(tmp_path), "grupo": [], "editar": False}
    llamada = {"index": 0, "id": "id1", "type": "function", "function": {
        "name": "editar_archivo", "arguments": json.dumps({"ruta": "uno.txt", "antes": "original", "despues": "nuevo"})
    }}
    datos = (
        "data: " + json.dumps({"choices": [{"delta": {"tool_calls": [llamada]}}]}) + "\n\n"
        + 'data: {"choices":[{"delta":{},"finish_reason":"tool_calls"}]}\n\n'
        + "data: [DONE]\n\n"
    )
    with httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(200, text=datos))) as cliente:
        assert chat.responder(cliente, "trabajo", [{"role": "user", "content": "edita"}], contexto=contexto) == ""
    assert archivo.read_text(encoding="utf-8") == "original"


def test_chat_desarrollador_edita_con_confirmacion(tmp_path, monkeypatch):
    archivo = tmp_path / "uno.txt"
    archivo.write_text("original", encoding="utf-8")
    confirmar = []
    monkeypatch.setattr(chat, "_confirmar_edicion", lambda ruta, diff: confirmar.append((ruta, diff)) or True)
    contexto = {"archivos": HerramientasProyecto(tmp_path), "grupo": [], "editar": True}
    peticiones = []
    llamada = {"index": 0, "id": "id1", "type": "function", "function": {
        "name": "editar_archivo", "arguments": json.dumps({"ruta": "uno.txt", "antes": "original", "despues": "nuevo"})
    }}

    def servidor(request):
        peticiones.append(json.loads(request.content))
        if len(peticiones) == 1:
            eventos = [
                {"choices": [{"delta": {"tool_calls": [llamada]}}]},
                {"choices": [{"delta": {}, "finish_reason": "tool_calls"}]},
            ]
        else:
            eventos = [{"choices": [{"delta": {"content": "Hecho."}, "finish_reason": "stop"}]}]
        datos = "".join("data: " + json.dumps(evento) + "\n\n" for evento in eventos) + "data: [DONE]\n\n"
        return httpx.Response(200, text=datos)

    with httpx.Client(transport=httpx.MockTransport(servidor)) as cliente:
        assert chat.responder(cliente, "desarrollador", [{"role": "user", "content": "edita"}],
                              contexto=contexto) == "Hecho."
    assert archivo.read_text(encoding="utf-8") == "nuevo"
    assert len(confirmar) == 1 and "-original" in confirmar[0][1] and "+nuevo" in confirmar[0][1]


def test_chat_y_api_completan_ciclo_de_herramienta(tmp_path, monkeypatch):
    (tmp_path / "uno.txt").write_text("contenido\n", encoding="utf-8")
    contexto = {"archivos": HerramientasProyecto(tmp_path), "grupo": [], "editar": False}
    peticiones = []
    agente = {"id": "demo", "modelo": "demo", "parametros": {}, "skills": "desarrollo",
              "editar_archivos": False, "motor": {"ctx_size": 8192, "parallel": 1}}
    skill = {"modo": "lectura", "herramientas": [], "herramientas_chat": ["leer_archivo"]}

    def motor(request):
        if request.url.path == "/tokenize":
            return httpx.Response(200, json={"tokens": [1] * 100})
        peticiones.append(json.loads(request.content))
        if len(peticiones) == 1:
            llamada = {"index": 0, "id": "id-1", "type": "function", "function": {
                "name": "leer_archivo", "arguments": '{"ruta":"uno.txt","inicio":1,"fin":1}'
            }}
            eventos = [
                {"choices": [{"index": 0, "delta": {"tool_calls": [llamada]}, "finish_reason": None}]},
                {"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]},
            ]
        else:
            eventos = [{"choices": [{"index": 0, "delta": {"content": "Leído."}, "finish_reason": "stop"}]}]
        datos = "".join("data: " + json.dumps(evento) + "\n\n" for evento in eventos) + "data: [DONE]\n\n"
        return httpx.Response(200, text=datos)

    async def llamar_api(request):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://test") as api:
            return await api.request(request.method, str(request.url), content=request.content, headers=request.headers)

    def transporte_api(request):
        respuesta = asyncio.run(llamar_api(request))
        return httpx.Response(respuesta.status_code, content=respuesta.content, headers=respuesta.headers)

    async def preparar_cliente_motor():
        return httpx.AsyncClient(transport=httpx.MockTransport(motor))

    cliente_motor = asyncio.run(preparar_cliente_motor())
    monkeypatch.setattr(main.app.state, "http", cliente_motor, raising=False)
    monkeypatch.setattr(main, "API_KEY", "")
    with (
        patch.object(main, "_agente_o_error", return_value=agente),
        patch.object(main, "_catalogo_proyectos", return_value=CatalogoProyectos({}, None, False)),
        patch.object(main, "_preparar_skills", return_value={"leer": skill}),
        patch.object(main, "construir_payload", side_effect=lambda a, s: {
            **s, "messages": [{"role": "system", "content": ""}, *s["messages"]]
        }),
        patch.object(main, "_preparar_motor", new=AsyncMock()),
        patch.object(main.coordinador, "liberar", new=AsyncMock()),
        httpx.Client(transport=httpx.MockTransport(transporte_api)) as cliente,
    ):
        mensajes = [{"role": "user", "content": "Lee uno.txt"}]
        assert chat.responder(cliente, "demo", mensajes, contexto=contexto) == "Leído."
    asyncio.run(cliente_motor.aclose())
    assert len(peticiones) == 2
    assert "herramientas_chat" not in peticiones[0]
    assert json.loads(peticiones[1]["messages"][-1]["content"])["resultado"]["contenido"] == "contenido"
