import asyncio
import json
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from starlette.requests import Request

from app import main
from app.servicios import skills
from app.servicios.herramientas_chat import herramientas_permitidas
from app.servicios.payload import construir_payload
from app.servicios.registro_agentes import _validar_agente


@pytest.mark.parametrize(("grupo", "texto", "esperadas"), [
    ("desarrollo", "Explícame el flujo de autenticación", ["explicar-codigo"]),
    ("desarrollo", "¿Dónde se define el router?", ["explicar-codigo"]),
    ("desarrollo", "Analiza la arquitectura del proyecto", ["explicar-codigo"]),
    ("desarrollo", "Análisis de la arquitectura MVC", ["explicar-codigo"]),
    ("desarrollo", "Corrige el error de inicio", ["depurar-errores"]),
    ("desarrollo", "Depura este traceback", ["depurar-errores"]),
    ("desarrollo", "Revisa este cambio", ["revisar-codigo"]),
    ("desarrollo", "Haz code review del módulo", ["revisar-codigo"]),
    ("desarrollo", "Escribe tests para el router", ["escribir-tests"]),
    ("desarrollo", "Añade una prueba unitaria", ["escribir-tests"]),
    ("desarrollo", "Refactoriza el servicio", ["refactorizar"]),
    ("desarrollo", "Simplifica el código existente", ["refactorizar"]),
    ("desarrollo", "Diseña la interfaz", ["diseno-frontend"]),
    ("desarrollo", "Mejora la accesibilidad", ["diseno-frontend"]),
    ("desarrollo", "Documenta la API", ["documentar-codigo"]),
    ("desarrollo", "Actualiza el README", ["documentar-codigo"]),
    ("desarrollo", "Propón un mensaje de commit", ["mensajes-commit"]),
    ("desarrollo", "Revisa la interfaz", ["revisar-codigo", "diseno-frontend"]),
    ("desarrollo", "Contesta la pregunta", []),
    ("trabajo", "Investiga este tema", ["investigar-web"]),
    ("trabajo", "Busca en la web fuentes recientes", ["investigar-web"]),
    ("trabajo", "Resume el documento", ["resumir"]),
    ("trabajo", "Sintetiza este texto", ["resumir"]),
    ("trabajo", "Redacta un correo formal", ["redactar-correos"]),
    ("trabajo", "Prepara un email", ["redactar-correos"]),
    ("trabajo", "Compara estas opciones", ["comparar-opciones"]),
    ("trabajo", "Explica ventajas y desventajas", ["comparar-opciones"]),
    ("trabajo", "Organiza tareas del proyecto", ["organizar-tareas"]),
    ("trabajo", "Prepara una lista de tareas", ["organizar-tareas"]),
    ("trabajo", "Necesito una fórmula para Excel", ["formulas-hoja-calculo"]),
    ("trabajo", "Cómo sumar una celda", ["formulas-hoja-calculo"]),
    ("trabajo", "Redacta un informe para dirección", ["redactar-documentos"]),
    ("trabajo", "Traduce este párrafo", ["traducir"]),
    ("trabajo", "Extrae los datos en tabla", ["extraer-datos"]),
    ("trabajo", "Calcula el promedio", []),
])
def test_matcher_prompts(grupo, texto, esperadas):
    catalogo = skills.listar_skills()[grupo]["skills"]
    elegidas = skills.elegir_skills(texto, catalogo, {"buscar_en_web", "buscar_codigo"})
    assert [nombre for nombre, _ in elegidas] == esperadas


def test_grupo_base_unica_y_sin_skills():
    payload = {"messages": [
        {"role": "system", "content": "Sistema"},
        {"role": "user", "content": "Revisa la interfaz"},
    ]}
    activas = main._preparar_skills(payload, "desarrollo")
    assert set(activas) == {"revisar-codigo", "diseno-frontend"}
    assert payload["messages"][0]["content"].count("Separa los hechos observados") == 1
    otro = {"messages": [{"role": "system", "content": ""}, {"role": "user", "content": "Revisa"}]}
    assert main._preparar_skills(otro, []) == {}
    assert otro["messages"][0]["content"] == ""


def test_explicar_codigo_inyecta_flujo_y_herramientas_de_lectura(monkeypatch):
    monkeypatch.setattr(main, "CODE_SEARCH_ENABLED", True)
    monkeypatch.setattr(main, "SKILLS_TOOL_FILTER_ENABLED", True)
    agente = {"perfil_prompt": "desarrollo", "parametros": {}}
    payload = construir_payload(agente, {
        "messages": [{"role": "user", "content": "Explica el flujo de autenticación"}],
    })
    activas = main._preparar_skills(payload, "desarrollo")
    locales = herramientas_permitidas(activas, False)
    main._agregar_herramienta_busqueda(payload, activas, codigo=True, externas_chat=locales)

    sistema = payload["messages"][0]["content"]
    assert set(activas) == {"explicar-codigo"}
    assert "confirma cada hallazgo relevante con leer_archivo" in sistema.lower()
    assert "mismo proyecto activo" in sistema
    nombres = {herramienta["function"]["name"] for herramienta in payload["tools"]}
    assert nombres == {"buscar_codigo", "buscar_texto", "listar_archivos", "leer_archivo"}
    assert "indexar_proyecto" not in nombres


def test_auditoria_frontend_aplica_lectura_sin_mutar_catalogo():
    payload = {"messages": [
        {"role": "system", "content": ""},
        {"role": "user", "content": "Audita la interfaz"},
    ]}
    activas = main._preparar_skills(payload, "desarrollo")
    assert activas["diseno-frontend"]["modo"] == "lectura"
    assert skills.listar_skills()["desarrollo"]["skills"]["diseno-frontend"]["modo"] == "escritura"


def test_seleccion_ignora_resultados_y_contexto():
    mensajes = [
        {"role": "user", "content": "<task>Explica el flujo</task>"},
        {"role": "assistant", "content": "Buscando."},
        {"role": "tool", "content": "Revisa la interfaz"},
        {"role": "user", "content": "<tool_result>Escribe tests</tool_result><environment_details>Revisa</environment_details>"},
    ]
    assert main._texto_ultima_peticion(mensajes) == "Explica el flujo"


def test_endpoint_inyecta_skills_y_filtra_tools(monkeypatch):
    async def ejecutar():
        recibidas = []
        def responder(request):
            recibidas.append(json.loads(request.content))
            return httpx.Response(200, json={"choices": [{
                "message": {"role": "assistant", "content": "Listo"}, "finish_reason": "stop"
            }]})

        agente = {
            "id": "trabajo", "modelo": "modelo", "parametros": {}, "skills": "trabajo",
            "motor": {"ctx_size": 8192, "parallel": 1},
        }
        async with httpx.AsyncClient(transport=httpx.MockTransport(responder)) as cliente:
            monkeypatch.setattr(main.app.state, "http", cliente, raising=False)
            solicitud = {
                "model": "trabajo",
                "messages": [{"role": "user", "content": "Resume el texto"}],
                "skills": ["resumir"],
                "tools": [{"type": "function", "function": {"name": "editar_archivo"}}],
            }
            request = Request({"type": "http", "app": main.app, "headers": []})
            with patch.object(main, "_agente_o_error", return_value=agente), patch.object(
                main, "_preparar_motor", new=AsyncMock()
            ), patch.object(main.coordinador, "liberar", new=AsyncMock()):
                respuesta = await main.completar_chat(request, solicitud)
        assert json.loads(respuesta.body)["choices"][0]["message"]["content"] == "Listo"
        assert "skills" not in recibidas[0] and "tools" not in recibidas[0]
        assert "No inventes datos" in recibidas[0]["messages"][0]["content"]
        assert "Instrucciones de la skill resumir" in recibidas[0]["messages"][0]["content"]
    asyncio.run(ejecutar())


def test_requiere_y_normalizacion():
    catalogo = skills.listar_skills()["trabajo"]["skills"]
    assert skills.elegir_skills("INVESTÍGA el tema", catalogo, set()) == []
    assert skills.elegir_skills("INVESTÍGA el tema", catalogo, {"buscar_en_web"}) == [
        ("investigar-web", 1)
    ]


def test_puntaje_prioridad_y_maximo_dos():
    catalogo = {
        "a": {"triggers": ["uno"], "prioridad": 1, "requiere": []},
        "b": {"triggers": ["uno", "dos"], "prioridad": 0, "requiere": []},
        "c": {"triggers": ["uno"], "prioridad": 3, "requiere": []},
    }
    assert skills.elegir_skills("UNO dos", catalogo, set()) == [("b", 2), ("c", 1)]


def test_validar_grupo_agente():
    agente = {"id": "a", "nombre": "A", "descripcion": "A", "modelo": "m"}
    assert _validar_agente(agente, "a.yaml")["skills"] == []
    assert _validar_agente({**agente, "skills": "trabajo"}, "a.yaml")["skills"] == "trabajo"
    for valor in ("otro", ["trabajo"], None, {}, 1):
        with pytest.raises(ValueError, match="skills"):
            _validar_agente({**agente, "skills": valor}, "a.yaml")


def test_cache_recarga_y_validacion(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(skills, "SKILLS_DIR", tmp_path)
    grupo = tmp_path / "desarrollo"
    carpeta = grupo / "ejemplo"
    carpeta.mkdir(parents=True)
    (grupo / "_base.md").write_text("Base", encoding="utf-8")
    ruta = carpeta / "SKILL.md"
    plantilla = (
        "---\nname: ejemplo\ndescription: Ejemplo\ntriggers: [explic]\n"
        "prioridad: 1\nmodo: lectura\nherramientas: []\nrequiere: []\n---\n"
    )
    ruta.write_text(plantilla + "Primera", encoding="utf-8")
    primero = skills.listar_skills()
    assert skills.listar_skills() is primero
    ruta.write_text(plantilla + "Segunda versión", encoding="utf-8")
    assert skills.listar_skills()["desarrollo"]["skills"]["ejemplo"]["content"] == "Segunda versión"
    ruta.write_text(plantilla.replace("herramientas: []", "herramientas: [inventada]") + "X", encoding="utf-8")
    assert not skills.listar_skills()["desarrollo"]["skills"]
    assert "Herramientas inexistentes" in caplog.text


def test_trigger_duplicado_entre_skills(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(skills, "SKILLS_DIR", tmp_path)
    grupo = tmp_path / "trabajo"
    grupo.mkdir()
    (grupo / "_base.md").write_text("Base", encoding="utf-8")
    for nombre in ("uno", "dos"):
        carpeta = grupo / nombre
        carpeta.mkdir()
        (carpeta / "SKILL.md").write_text(
            f"---\nname: {nombre}\ndescription: Ejemplo\ntriggers: [revis]\n"
            "prioridad: 1\nmodo: lectura\nherramientas: []\nrequiere: []\n---\nContenido",
            encoding="utf-8",
        )
    skills.listar_skills()
    assert "Trigger duplicado" in caplog.text


def test_lista_blanca_y_modo_lectura(monkeypatch):
    monkeypatch.setattr(main, "WEB_SEARCH_ENABLED", True)
    activas = {
        "a": {"modo": "lectura", "herramientas": ["buscar_codigo"]},
        "b": {"modo": "escritura", "herramientas": ["buscar_en_web", "indexar_proyecto"]},
    }
    payload = {"tools": [{"type": "function", "function": {"name": "editar_archivo"}}]}
    main._agregar_herramienta_busqueda(payload, activas, codigo=True)
    assert {t["function"]["name"] for t in payload["tools"]} == {"buscar_codigo", "buscar_en_web"}
    main._agregar_herramienta_busqueda(payload := {}, {
        "sin-herramientas": {"modo": "lectura", "herramientas": []}
    }, codigo=True)
    assert "tools" not in payload


def test_desactivar_filtros_restaura_herramientas_cliente(monkeypatch):
    monkeypatch.setattr(main, "SKILLS_TOOL_FILTER_ENABLED", False)
    monkeypatch.setattr(main, "SKILLS_READ_ONLY_ENABLED", False)
    cliente = {"type": "function", "function": {"name": "editar_archivo"}}
    payload = {"tools": [cliente]}
    main._agregar_herramienta_busqueda(
        payload, {"ejemplo": {"modo": "lectura", "herramientas": []}}, codigo=False
    )
    assert cliente in payload["tools"]


def test_tool_choice_no_se_sobrescribe_silenciosamente(monkeypatch):
    monkeypatch.setattr(main, "WEB_SEARCH_ENABLED", True)
    activas = {"a": {"modo": "lectura", "herramientas": ["buscar_en_web"]}}
    payload = {"tool_choice": "none"}
    main._agregar_herramienta_busqueda(payload, activas)
    assert payload["tool_choice"] == "none"
    payload = {"tool_choice": {"type": "function", "function": {"name": "editar_archivo"}}}
    with pytest.raises(main.HTTPException) as error:
        main._agregar_herramienta_busqueda(payload, activas)
    assert error.value.status_code == 400


def llamada(nombre, argumentos, identificador="call-1"):
    return {"id": identificador, "type": "function", "function": {
        "name": nombre, "arguments": json.dumps(argumentos),
    }}


def test_control_repeticiones_limite_y_bloqueo(monkeypatch):
    async def ejecutar():
        activas = {"a": {"modo": "lectura", "herramientas": ["buscar_en_web"]}}
        payload = {"tools": [main.HERRAMIENTA_BUSQUEDA_WEB]}
        control = main._ControlHerramientas(payload, activas)
        async with httpx.AsyncClient() as cliente:
            with patch.object(main, "buscar_en_searxng", new=AsyncMock(return_value="OK")) as buscar:
                primero = await control.ejecutar(cliente, [llamada("buscar_en_web", {"query": "x"})], False)
                segundo = await control.ejecutar(cliente, [llamada("buscar_en_web", {"query": "x"})], False)
                tercero = await control.ejecutar(cliente, [llamada("buscar_en_web", {"query": "x"})], False)
                assert buscar.await_count == 1
        assert primero[0]["content"] == "OK"
        assert "cambia de método" in segundo[0]["content"]
        assert "tercera" in tercero[0]["content"]
        assert "tools" not in payload
        control = main._ControlHerramientas({"tools": [main.HERRAMIENTA_BUSQUEDA_WEB]}, activas)
        async with httpx.AsyncClient() as cliente:
            bloqueada = await control.ejecutar(cliente, [llamada("indexar_proyecto", {})], True)
        assert "modo lectura" in bloqueada[0]["content"]
        monkeypatch.setattr(main, "MAX_TOOL_CALLS", 2)
        control = main._ControlHerramientas({"tools": [main.HERRAMIENTA_BUSQUEDA_WEB]}, activas)
        async with httpx.AsyncClient() as cliente:
            with patch.object(main, "buscar_en_searxng", new=AsyncMock(return_value="OK")) as buscar:
                await control.ejecutar(cliente, [llamada("buscar_en_web", {"query": "a"})], False)
                resultado = await control.ejecutar(cliente, [llamada("buscar_en_web", {"query": "b"})], False)
                assert buscar.await_count == 2
        assert "Límite" in resultado[0]["content"] and control.cortado
    asyncio.run(ejecutar())


def test_limite_predeterminado_de_doce_llamadas():
    async def ejecutar():
        control = main._ControlHerramientas({"tools": [main.HERRAMIENTA_BUSQUEDA_WEB]}, {})
        lote = [llamada("buscar_en_web", {"query": str(i)}, f"id-{i}") for i in range(13)]
        async with httpx.AsyncClient() as cliente:
            with patch.object(main, "MAX_TOOL_CALLS", 12), patch.object(
                main, "buscar_en_searxng", new=AsyncMock(return_value="OK")
            ) as buscar:
                resultados = await control.ejecutar(cliente, lote, False)
        assert buscar.await_count == 12
        assert "Límite" in resultados[11]["content"]
        assert "Límite" in resultados[12]["content"]
        assert control.cortado
    asyncio.run(ejecutar())


def test_execute_textual_bloqueado_llega_al_control():
    activas = {"revision": {"modo": "lectura", "herramientas": []}}
    limpio, llamadas = main._extraer_bloques_execute(
        '<execute>indexar_proyecto();</execute>', {}, activas, True
    )
    assert limpio == ""
    async def ejecutar():
        async with httpx.AsyncClient() as cliente:
            with patch.object(main, "_indexar_codigo_interno", new=AsyncMock()) as indexar:
                resultado = await main._ControlHerramientas({}, activas).ejecutar(cliente, llamadas, True)
                indexar.assert_not_awaited()
        assert "modo lectura" in resultado[0]["content"]
    asyncio.run(ejecutar())


def test_desactivar_limite_y_repeticiones(monkeypatch):
    monkeypatch.setattr(main, "TOOL_CALL_LIMIT_ENABLED", False)
    monkeypatch.setattr(main, "TOOL_REPEAT_DETECTION_ENABLED", False)
    monkeypatch.setattr(main, "MAX_TOOL_CALLS", 1)

    async def ejecutar():
        control = main._ControlHerramientas({"tools": [main.HERRAMIENTA_BUSQUEDA_WEB]}, {})
        async with httpx.AsyncClient() as cliente:
            with patch.object(main, "buscar_en_searxng", new=AsyncMock(return_value="OK")) as buscar:
                for _ in range(3):
                    assert (await control.ejecutar(cliente, [llamada("buscar_en_web", {"query": "x"})], False))[0]["content"] == "OK"
                assert buscar.await_count == 3
        assert not control.cortado
    asyncio.run(ejecutar())


def test_lote_invalido_no_ejecuta_ninguna_llamada():
    async def ejecutar():
        control = main._ControlHerramientas({"tools": [main.HERRAMIENTA_BUSQUEDA_WEB]}, {})
        async with httpx.AsyncClient() as cliente:
            with patch.object(main, "buscar_en_searxng", new=AsyncMock()) as buscar:
                with pytest.raises(main.HTTPException):
                    await control.ejecutar(cliente, [
                        llamada("buscar_en_web", {"query": "válida"}, "una"),
                        llamada("buscar_en_web", {"query": ""}, "dos"),
                    ], False)
                buscar.assert_not_awaited()
    asyncio.run(ejecutar())


def test_historial_cuenta_limite_y_reinicia_en_el_siguiente_turno(monkeypatch):
    monkeypatch.setattr(main, "MAX_TOOL_CALLS", 12)
    mensajes = [{"role": "system", "content": "Sistema"}, {"role": "user", "content": "Busca"}]
    mensajes.extend(
        {"role": "assistant", "tool_calls": [llamada("leer_lineas", {"linea": i}, f"id-{i}")]}
        for i in range(12)
    )
    payload = {"messages": mensajes, "tools": [{"type": "function", "function": {"name": "leer_lineas"}}]}
    control = main._ControlHerramientas(payload, {})
    assert control.total == 12 and control.cortado
    assert "tools" not in payload and "Límite" in payload["messages"][0]["content"]
    mensajes.append({"role": "user", "content": "Nueva pregunta"})
    assert main._ControlHerramientas({"messages": mensajes}, {}).total == 0


@pytest.mark.parametrize("stream", [False, True])
def test_repeticiones_cliente_desde_historial_en_endpoint(stream, monkeypatch):
    async def ejecutar():
        peticiones = []
        def responder(request):
            peticiones.append(json.loads(request.content))
            if len(peticiones) < 3:
                tool = llamada("leer_lineas", {"ruta": "archivo", "linea": 1}, f"nueva-{len(peticiones)}")
                if stream:
                    fragmentos = [
                        {"choices": [{"index": 0, "delta": {"tool_calls": [{"index": 0, **tool}]}, "finish_reason": None}]},
                        {"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]},
                    ]
                else:
                    return httpx.Response(200, json={"choices": [{
                        "message": {"role": "assistant", "tool_calls": [tool]}, "finish_reason": "tool_calls"
                    }]})
            elif stream:
                fragmentos = [{"choices": [{"index": 0, "delta": {"content": "Listo"}, "finish_reason": "stop"}]}]
            else:
                return httpx.Response(200, json={"choices": [{
                    "message": {"role": "assistant", "content": "Listo"}, "finish_reason": "stop"
                }]})
            contenido = b"".join(b"data: " + json.dumps(x).encode() + b"\n\n" for x in fragmentos)
            return httpx.Response(200, content=contenido + b"data: [DONE]\n\n")

        agente = {
            "id": "demo", "modelo": "modelo", "parametros": {}, "skills": [],
            "motor": {"ctx_size": 8192, "parallel": 1},
        }
        anterior = llamada("leer_lineas", {"linea": 1, "ruta": "archivo"}, "anterior")
        solicitud = {
            "model": "demo", "stream": stream,
            "messages": [
                {"role": "user", "content": "Lee el archivo"},
                {"role": "assistant", "content": None, "tool_calls": [anterior]},
                {"role": "tool", "tool_call_id": "anterior", "content": "resultado"},
            ],
            "tools": [{"type": "function", "function": {"name": "leer_lineas"}}],
        }
        async with httpx.AsyncClient(transport=httpx.MockTransport(responder)) as cliente:
            monkeypatch.setattr(main.app.state, "http", cliente, raising=False)
            request = Request({"type": "http", "app": main.app, "headers": []})
            with patch.object(main, "_agente_o_error", return_value=agente), patch.object(
                main, "_preparar_motor", new=AsyncMock()
            ), patch.object(main.coordinador, "liberar", new=AsyncMock()):
                respuesta = await main.completar_chat(request, solicitud)
                salida = b"".join([x async for x in respuesta.body_iterator]) if stream else respuesta.body
        assert b"Listo" in salida and b"leer_lineas" not in salida
        assert "cambia de método" in peticiones[1]["messages"][-1]["content"]
        assert "tercera" in peticiones[2]["messages"][-1]["content"]
        assert "tools" not in peticiones[2]
    asyncio.run(ejecutar())


@pytest.mark.parametrize("stream", [False, True])
def test_bloqueo_en_ambos_ciclos(stream):
    async def ejecutar():
        activas = {"revision": {"modo": "lectura", "herramientas": []}}
        llamadas = [llamada("editar_archivo", {"ruta": "x"})]
        peticiones = []

        def responder(request):
            peticiones.append(json.loads(request.content))
            if stream:
                datos = {"choices": [{"index": 0, "delta": {"content": "Listo"}, "finish_reason": "stop"}]}
                return httpx.Response(200, content=b"data: " + json.dumps(datos).encode() + b"\n\ndata: [DONE]\n\n")
            return httpx.Response(200, json={"choices": [{"message": {"content": "Listo"}, "finish_reason": "stop"}]})

        payload = {"messages": [{"role": "user", "content": "Revisa"}]}
        async with httpx.AsyncClient(transport=httpx.MockTransport(responder)) as cliente:
            if stream:
                evento = {"choices": [{"index": 0, "delta": {"tool_calls": [
                    {"index": 0, **llamadas[0]}
                ]}, "finish_reason": None}]}
                fin = {"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]}
                contenido = b"".join(b"data: " + json.dumps(x).encode() + b"\n\n" for x in (evento, fin)) + b"data: [DONE]\n\n"
                respuesta = httpx.Response(200, content=contenido)
                salida = b"".join([x async for x in main._completar_con_stream(cliente, payload, respuesta, activas)])
                assert b"editar_archivo" not in salida
            else:
                respuestas = iter([
                    httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "tool_calls": llamadas}, "finish_reason": "tool_calls"}]}),
                    httpx.Response(200, json={"choices": [{"message": {"content": "Listo"}, "finish_reason": "stop"}]}),
                ])
                async def enviar(request, **kwargs):
                    peticiones.append(json.loads(request.content))
                    return next(respuestas)
                with patch.object(cliente, "send", side_effect=enviar):
                    await main._completar_sin_stream(cliente, payload, activas)
            assert "modo lectura" in peticiones[-1]["messages"][-1]["content"]
    asyncio.run(ejecutar())
