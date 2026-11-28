import asyncio
import json
from unittest.mock import AsyncMock, patch

import httpx
import pytest
import yaml

from app import main
from app.servicios.indice_codigo import IndiceCodigo
from app.servicios.proyectos import cargar_proyectos


@pytest.fixture
def catalogo(tmp_path, monkeypatch):
    a = tmp_path / "uno"
    b = tmp_path / "dos"
    a.mkdir()
    b.mkdir()
    archivo = tmp_path / "proyectos.yaml"
    archivo.write_text(yaml.safe_dump({
        "predeterminado": "uno",
        "proyectos": [{"nombre": "uno", "ruta": str(a)}, {"nombre": "dos", "ruta": str(b)}],
    }), encoding="utf-8")
    monkeypatch.setattr(main, "PROYECTOS_PATH", archivo)
    monkeypatch.setattr(main, "CODE_SEARCH_WORKSPACE", a)
    monkeypatch.setattr(main, "LOG_DIR", tmp_path / "logs")
    monkeypatch.setattr(main, "EMBEDDINGS_MODEL", "modelo")
    return cargar_proyectos(archivo, a)


def llamada(proyecto):
    return {
        "id": "uno", "type": "function",
        "function": {"name": "buscar_codigo", "arguments": json.dumps({
            "consulta": "login", "proyecto": proyecto,
        })},
    }


@pytest.mark.parametrize("nombre", ["inexistente", "../dos", r"C:\fuera", "uno/dos"])
def test_proyecto_invalido_no_se_ejecuta(catalogo, nombre):
    with patch.object(main, "_buscar_codigo_interno", new=AsyncMock()) as buscar:
        resultado = asyncio.run(main._ejecutar_herramientas(None, [llamada(nombre)], {}, True, catalogo))
    assert "Proyecto inválido" in resultado[0]["content"]
    assert "uno, dos" in resultado[0]["content"]
    buscar.assert_not_awaited()


def test_esquema_y_proyecto_de_conversacion(catalogo):
    payload = {}
    main._agregar_herramienta_busqueda(payload, {}, True, catalogo)
    assert [t["function"]["name"] for t in payload["tools"]][:2] == [
        "buscar_codigo", "indexar_proyecto"
    ]
    assert payload["tools"][0]["function"]["parameters"]["properties"]["proyecto"]["enum"] == [
        "uno", "dos"
    ]
    sin_nombre = llamada("dos")
    sin_nombre["function"]["arguments"] = '{"consulta":"login"}'
    with patch.object(main, "_buscar_codigo_interno", new=AsyncMock(return_value="ok")) as buscar:
        asyncio.run(main._ejecutar_herramientas(None, [sin_nombre], {}, True, catalogo, "dos"))
    buscar.assert_awaited_once_with("login", 3, catalogo, "dos")


def test_peticion_proyecto_invalido_y_sin_indice(catalogo):
    async def verificar():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=main.app), base_url="http://test"
        ) as cliente:
            with patch.object(main, "API_KEY", ""):
                respuesta = await cliente.post("/v1/chat/completions", json={
                    "model": "demo", "messages": [{"role": "user", "content": "hola"}],
                    "proyecto": "../dos",
                })
                assert respuesta.status_code == 400
                assert "uno, dos" in respuesta.json()["error"]["message"]
                listado = await cliente.get("/proyectos")
                assert listado.json() == {"proyectos": ["uno", "dos"], "predeterminado": "uno"}
        with patch.object(main, "_asegurar_motor_embeddings", new=AsyncMock()) as asegurar:
            resultado = await main._buscar_codigo_interno("login", 3, catalogo, "dos")
        assert "no está indexado" in resultado
        asegurar.assert_not_awaited()
    asyncio.run(verificar())


def test_resultado_incluye_proyecto(catalogo):
    indice = main._crear_indice_codigo_interno(catalogo, "dos")
    indice.ruta.parent.mkdir(parents=True)
    indice.ruta.touch()
    with (
        patch.object(main, "_crear_indice_codigo_interno", return_value=indice),
        patch.object(main, "_asegurar_motor_embeddings", new=AsyncMock()),
        patch.object(indice, "buscar", return_value=[{"ruta": "dos.py"}]),
    ):
        resultado = asyncio.run(main._buscar_codigo_interno("login", 3, catalogo, "dos"))
    assert json.loads(resultado)["proyecto"] == "dos"
    assert json.loads(resultado)["resultados"][0]["ruta"] == "dos.py"


def test_chat_envia_proyecto_al_control_no_al_motor(catalogo, monkeypatch):
    monkeypatch.setattr(main.app.state, "http", None, raising=False)
    async def verificar():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=main.app), base_url="http://test"
        ) as cliente:
            with (
                patch.object(main, "API_KEY", ""),
                patch.object(main, "_agente_o_error", return_value={}),
                patch.object(main, "construir_payload", side_effect=lambda agente, solicitud: dict(solicitud)),
                patch.object(main, "_preparar_skills", return_value={}),
                patch.object(main, "_usar_busqueda_codigo", return_value=True),
                patch.object(main, "_inyectar_herramientas"),
                patch.object(main, "_contexto_por_slot", return_value=2048),
                patch.object(main, "_preparar_motor", new=AsyncMock()),
                patch.object(main.coordinador, "liberar", new=AsyncMock()),
                patch.object(main, "_completar_sin_stream", new=AsyncMock(return_value={"ok": True})) as completar,
            ):
                respuesta = await cliente.post("/v1/chat/completions", json={
                    "model": "demo", "messages": [{"role": "user", "content": "hola"}],
                    "proyecto": "dos",
                })
        assert respuesta.status_code == 200
        args = completar.await_args.args
        assert "proyecto" not in args[1]
        assert args[5].proyecto == "dos"
    asyncio.run(verificar())


def test_sin_archivo_conserva_indice_y_herramienta(tmp_path, monkeypatch):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    monkeypatch.setattr(main, "PROYECTOS_PATH", tmp_path / "no-existe.yaml")
    monkeypatch.setattr(main, "CODE_SEARCH_WORKSPACE", workspace)
    monkeypatch.setattr(main, "LOG_DIR", tmp_path / "logs")
    monkeypatch.setattr(main, "EMBEDDINGS_MODEL", "modelo")
    catalogo = main._catalogo_proyectos()
    indice = main._crear_indice_codigo_interno()
    legado = IndiceCodigo(workspace, tmp_path / "logs" / "indices", "http://localhost", "modelo", "")
    assert indice.ruta == legado.ruta
    assert not catalogo.configurado
    payload = {}
    main._agregar_herramienta_busqueda(payload, {}, True, catalogo)
    assert "proyecto" not in payload["tools"][0]["function"]["parameters"]["properties"]


@pytest.mark.parametrize("valor", ["null", ""])
def test_catalogo_sin_predeterminado_exige_seleccion(tmp_path, monkeypatch, valor):
    archivo = tmp_path / "proyectos.yaml"
    archivo.write_text(f"predeterminado: {valor}\nproyectos:\n  - nombre: uno\n    ruta: '{tmp_path}'\n",
                       encoding="utf-8")
    monkeypatch.setattr(main, "PROYECTOS_PATH", archivo)
    catalogo = cargar_proyectos(archivo, tmp_path)
    assert catalogo.predeterminado is None
    assert catalogo.seleccionar("uno") == "uno"
    with pytest.raises(ValueError, match="No hay proyecto seleccionado"):
        catalogo.seleccionar(None)
    assert catalogo.directorio_indice("uno", tmp_path) == tmp_path / "proyecto-uno"

    async def verificar():
        with patch.object(main, "API_KEY", ""):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=main.app), base_url="http://test"
            ) as cliente:
                respuesta = await cliente.get("/proyectos")
        assert respuesta.json() == {"proyectos": ["uno"], "predeterminado": None}
        busqueda = llamada("uno")
        busqueda["function"]["arguments"] = '{"consulta":"login"}'
        indexar = {"id": "dos", "type": "function",
                   "function": {"name": "indexar_proyecto", "arguments": "{}"}}
        with (patch.object(main, "_buscar_codigo_interno", new=AsyncMock()) as buscar,
              patch.object(main, "_indexar_codigo_interno", new=AsyncMock()) as indexador):
            resultados = await main._ejecutar_herramientas(None, [busqueda, indexar], {}, True, catalogo)
            assert all("No hay proyecto seleccionado" in item["content"] for item in resultados)
            buscar.assert_not_awaited()
            indexador.assert_not_awaited()
            await main._ejecutar_herramientas(None, [busqueda, indexar], {}, True, catalogo, "uno")
            buscar.assert_awaited_once()
            indexador.assert_awaited_once()
    asyncio.run(verificar())


def test_catalogo_rechaza_predeterminado_desconocido(tmp_path):
    archivo = tmp_path / "proyectos.yaml"
    archivo.write_text(f"predeterminado: otro\nproyectos:\n  - nombre: uno\n    ruta: '{tmp_path}'\n",
                       encoding="utf-8")
    with pytest.raises(ValueError, match="Proyecto inválido"):
        cargar_proyectos(archivo, None)


def test_api_sin_predeterminado_admite_chat_y_proyecto_explicito(catalogo, monkeypatch):
    sin_defecto = main.CatalogoProyectos(catalogo.rutas, None, True)
    monkeypatch.setattr(main.app.state, "http", None, raising=False)

    async def verificar():
        with (patch.object(main, "_catalogo_proyectos", return_value=sin_defecto),
              patch.object(main, "API_KEY", ""),
              patch.object(main, "_agente_o_error", return_value={}),
              patch.object(main, "construir_payload", side_effect=lambda agente, solicitud: dict(solicitud)),
              patch.object(main, "_preparar_skills", return_value={}),
              patch.object(main, "_usar_busqueda_codigo", return_value=True),
              patch.object(main, "_inyectar_herramientas"),
              patch.object(main, "_contexto_por_slot", return_value=2048),
              patch.object(main, "_preparar_motor", new=AsyncMock()),
              patch.object(main.coordinador, "liberar", new=AsyncMock()),
              patch.object(main, "_completar_sin_stream", new=AsyncMock(return_value={"ok": True})) as completar):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=main.app), base_url="http://test"
            ) as cliente:
                for proyecto in (None, "dos"):
                    solicitud = {"model": "demo", "messages": [{"role": "user", "content": "hola"}]}
                    if proyecto is not None:
                        solicitud["proyecto"] = proyecto
                    respuesta = await cliente.post("/v1/chat/completions", json=solicitud)
                    assert respuesta.status_code == 200
                    assert completar.await_args.args[5].proyecto == proyecto
    asyncio.run(verificar())


def test_cache_perezosa_aislada_y_reindexacion(catalogo):
    raiz = main.LOG_DIR / "indices"
    uno = main._crear_indice_codigo_interno(catalogo, "uno")
    dos = main._crear_indice_codigo_interno(catalogo, "dos")
    legado = IndiceCodigo(catalogo.rutas["uno"], raiz, "http://localhost", "modelo", "")
    assert uno.ruta == legado.ruta
    assert dos.ruta.parent == raiz / "proyecto-dos"
    (catalogo.rutas["uno"] / "uno.py").write_text("contenido uno", encoding="utf-8")
    (catalogo.rutas["dos"] / "dos.py").write_text("contenido dos", encoding="utf-8")
    with (
        patch.object(IndiceCodigo, "_cache_vectores", {}),
        patch.object(IndiceCodigo, "_archivos_git", side_effect=[["uno.py"], ["dos.py"], ["uno.py"]]),
        patch.object(IndiceCodigo, "_embedding", return_value=[1.0, 0.0]),
    ):
        uno.indexar()
        dos.indexar()
        assert not IndiceCodigo._cache_vectores
        assert uno.buscar("consulta")[0]["texto"] == "contenido uno"
        assert list(IndiceCodigo._cache_vectores) == ["uno"]
        assert dos.buscar("consulta")[0]["texto"] == "contenido dos"
        assert set(IndiceCodigo._cache_vectores) == {"uno", "dos"}
        cache_dos = IndiceCodigo._cache_vectores["dos"]
        (catalogo.rutas["uno"] / "uno.py").write_text("contenido actualizado", encoding="utf-8")
        uno.indexar(reconstruir=True)
        assert uno.buscar("consulta")[0]["texto"] == "contenido actualizado"
        assert IndiceCodigo._cache_vectores["dos"] is cache_dos
        assert dos.buscar("consulta")[0]["texto"] == "contenido dos"


@pytest.mark.parametrize("nombre", ["..", "uno/dos", r"C:\fuera", "UNO"])
def test_configuracion_rechaza_nombres_peligrosos(tmp_path, nombre):
    archivo = tmp_path / "proyectos.yaml"
    archivo.write_text(yaml.safe_dump({
        "predeterminado": "uno",
        "proyectos": [
            {"nombre": "uno", "ruta": str(tmp_path)},
            {"nombre": nombre, "ruta": str(tmp_path)},
        ],
    }), encoding="utf-8")
    with pytest.raises(ValueError):
        cargar_proyectos(archivo, None)
