import asyncio
import copy
import json
import socket
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx

from app.main import app
from app.nucleo import config
from app.servicios import chat
from app.servicios.configuracion_chat import Agente, ConfiguracionChat
from app.servicios.memoria import RepositorioMemoria
from app.servicios import skills


class SkillsTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.raiz = Path(self.temp.name)
        self.workspace = self.raiz / "workspace-alfa"
        self.workspace.mkdir()
        self.workspace_beta = self.raiz / "workspace-beta"
        self.workspace_beta.mkdir()
        ruta_beta = str(self.workspace_beta).replace("/", "\\")
        self.skills_dir = self.raiz / "skills"
        self.skills_dir.mkdir()
        self.workspaces_config = self.raiz / "workspaces.yaml"
        self.workspaces_config.write_text(
            "workspaces:\n"
            f"  - id: alfa\n    nombre: Proyecto Alfa\n    ruta: '{self.workspace}'\n"
            f"  - id: beta\n    nombre: Proyecto Beta\n    ruta: '{ruta_beta}'\n",
            encoding="utf-8",
        )
        (self.skills_dir / "memoria.yaml").write_text(
            "id: memoria\nnombre: Memoria\n"
            "descripcion: Acceso a la memoria.\n"
            "instrucciones: Guarda recuerdos solo cuando se solicite.\n"
            "herramientas: [memoria_buscar, memoria_guardar]\n"
            "habilitada: true\n",
            encoding="utf-8",
        )
        (self.skills_dir / "archivos.yaml").write_text(
            "id: archivos\nnombre: Archivos\n"
            "descripcion: Acceso a archivos temporales.\n"
            "instrucciones: Lista y lee archivos de texto.\n"
            "herramientas: [archivos_listar, archivos_leer, archivos_glob, archivos_buscar, archivos_grep]\n"
            "habilitada: true\n",
            encoding="utf-8",
        )
        (self.skills_dir / "web.yaml").write_text(
            "id: web\nnombre: Web\n"
            "descripcion: Lectura web con hosts autorizados.\n"
            "instrucciones: Consulta únicamente hosts permitidos.\n"
            "herramientas: [web_fetch, web_search]\n"
            "dominios_permitidos: [example.com]\n"
            "searxng_url: 'http://searxng.test:8080'\n"
            "habilitada: true\n",
            encoding="utf-8",
        )
        self.patches = [
            patch.object(config, "SKILLS_DIR", self.skills_dir),
            patch.object(config, "DATA_DIR", self.raiz / "data"),
            patch.object(config, "WORKSPACES_CONFIG_PATH", self.workspaces_config),
            patch.object(config, "API_KEY", "clave-de-prueba"),
        ]
        for item in self.patches:
            item.start()

    async def asyncTearDown(self):
        for item in reversed(self.patches):
            item.stop()
        self.temp.cleanup()

    async def solicitud(self, metodo, ruta, cuerpo=None):
        entrada = asyncio.Queue()
        if cuerpo is not None:
            entrada.put_nowait({
                "type": "http.request",
                "body": json.dumps(cuerpo).encode(),
            })
        enviados = []

        async def send(mensaje):
            enviados.append(mensaje)

        await app.manejar_http(
            {"path": ruta, "method": metodo}, entrada.get, send,
        )
        return enviados[0]["status"], json.loads(enviados[1]["body"])

    async def test_habilita_deshabilita_y_ejecuta_solo_herramientas_declaradas(self):
        estado, datos = await self.solicitud("GET", "/agent/skills")
        self.assertEqual(estado, 200)
        self.assertEqual(
            {skill["id"] for skill in datos["skills"]}, {"archivos", "memoria", "web"},
        )
        _, herramientas = skills.preparar(["archivos"])
        self.assertIn(
            "archivos_grep",
            {item["function"]["name"] for item in herramientas},
        )

        estado, deshabilitada = await self.solicitud(
            "PATCH", "/agent/skills/memoria", {"habilitada": False},
        )
        self.assertEqual(estado, 200)
        self.assertFalse(deshabilitada["habilitada"])
        estado, error = await self.solicitud("POST", "/agent/skills/execute", {
            "skill": "memoria", "herramienta": "memoria_buscar",
            "argumentos": {"consulta": "preferencia"},
        })
        self.assertEqual(estado, 403)

    async def test_memoria_skill_usa_sqlite_real_y_aisla_agentes(self):
        repo = RepositorioMemoria(self.raiz / "data" / "memoria.sqlite3")
        recuerdos = {}
        with patch.object(skills.memoria, "repositorio", repo):
            for agente in ("alfa", "beta"):
                estado, respuesta = await self.solicitud("POST", "/agent/skills/execute", {
                    "skill": "memoria",
                    "herramienta": "memoria_guardar",
                    "argumentos": {
                        "contenido": f"Configuracion privada del proyecto {agente}.",
                        "tipo": "largo",
                    },
                    "agente": agente,
                })
                self.assertEqual(estado, 200)
                recuerdos[agente] = respuesta["resultado"]["id"]

            for agente in ("alfa", "beta"):
                estado, respuesta = await self.solicitud("POST", "/agent/skills/execute", {
                    "skill": "memoria",
                    "herramienta": "memoria_buscar",
                    "argumentos": {"consulta": "configuracion proyecto"},
                    "agente": agente,
                })
                self.assertEqual(estado, 200)
                resultados = respuesta["resultado"]
                self.assertEqual([recuerdo["id"] for recuerdo in resultados], [recuerdos[agente]])
                self.assertEqual([recuerdo["agente"] for recuerdo in resultados], [agente])

        self.assertTrue(repo.ruta.is_file())

        await self.solicitud("PATCH", "/agent/skills/memoria", {"habilitada": True})
        with patch(
            "app.servicios.skills.memoria.ejecutar", new_callable=AsyncMock,
            return_value={"resultados": []},
        ) as ejecutar:
            estado, resultado = await self.solicitud("POST", "/agent/skills/execute", {
                "skill": "memoria", "herramienta": "memoria_buscar",
                "argumentos": {"consulta": "preferencia"},
            })
        self.assertEqual(estado, 200)
        self.assertEqual(resultado["resultado"], {"resultados": []})
        ejecutar.assert_awaited_once()

        estado, error = await self.solicitud("POST", "/agent/skills/execute", {
            "skill": "memoria", "herramienta": "ejecutar_shell", "argumentos": {},
        })
        self.assertEqual(estado, 403)

    async def test_listar_aclara_ruta_inexistente_y_permite_reintentar_raiz(self):
        (self.workspace / "archivo.txt").write_text("contenido", encoding="utf-8")
        llamada = {
            "id": "llamada", "function": {
                "name": "archivos_listar", "arguments": json.dumps({"ruta": "Proyecto Alfa"}),
            },
        }
        with self.assertLogs("servidor", level="WARNING") as registros:
            respuesta = await chat._ejecutar_llamada(llamada, ["archivos"], "agente", "alfa")
        error = json.loads(respuesta["content"])["error"]
        self.assertIn("ruta relativa", error)
        self.assertIn("workspace seleccionado", error)
        self.assertIn("archivos_listar", error)
        self.assertIn("ruta_no_encontrada", registros.output[0])
        self.assertNotIn("Proyecto Alfa", registros.output[0])

        llamada["function"]["arguments"] = "{}"
        respuesta = await chat._ejecutar_llamada(llamada, ["archivos"], "agente", "alfa")
        self.assertEqual(json.loads(respuesta["content"])["entradas"], [
            {"nombre": "archivo.txt", "tipo": "archivo"},
        ])

    async def test_chat_puede_reintentar_raiz_tras_error_de_ruta(self):
        (self.workspace / "archivo.txt").write_text("contenido", encoding="utf-8")
        mensajes_motor = []
        respuestas = iter([
            {
                "choices": [{"finish_reason": "tool_calls", "message": {
                    "role": "assistant", "tool_calls": [{
                        "id": "uno", "type": "function", "function": {
                            "name": "archivos_listar", "arguments": '{"ruta":"Proyecto Alfa"}',
                        },
                    }],
                }}],
            },
            {
                "choices": [{"finish_reason": "tool_calls", "message": {
                    "role": "assistant", "tool_calls": [{
                        "id": "dos", "type": "function", "function": {
                            "name": "archivos_listar", "arguments": "{}",
                        },
                    }],
                }}],
            },
            {"choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": "Listado."}}]},
        ])

        async def enviar(_configuracion, payload):
            mensajes_motor.append(copy.deepcopy(payload["messages"]))
            return httpx.Response(200, json=next(respuestas))

        motor = AsyncMock()
        motor.enviar.side_effect = enviar
        with patch("app.servicios.chat.motor", motor):
            _, resultado = await chat._completar_con_herramientas(
                None, {"messages": []}, {"archivos_listar"}, ["archivos"], "agente",
                chat.MetricasChat(), "alfa",
            )
        self.assertIn("archivos_listar", json.loads(mensajes_motor[1][-1]["content"])["error"])
        self.assertEqual(json.loads(mensajes_motor[2][-1]["content"])["entradas"], [
            {"nombre": "archivo.txt", "tipo": "archivo"},
        ])
        self.assertEqual(resultado["choices"][0]["message"]["content"], "Listado.")

    async def test_nombre_de_workspace_que_es_carpeta_real_no_se_reinterpreta(self):
        carpeta = self.workspace / "Proyecto Alfa"
        carpeta.mkdir()
        (carpeta / "interior.txt").write_text("contenido", encoding="utf-8")
        resultado = await skills.ejecutar(
            "archivos", "archivos_listar", {"ruta": "Proyecto Alfa"}, "agente", workspace_id="alfa",
        )
        self.assertEqual(resultado["entradas"], [{"nombre": "interior.txt", "tipo": "archivo"}])

    async def test_error_de_workspace_es_distinto_del_error_de_ruta(self):
        llamada = {
            "id": "llamada", "function": {"name": "archivos_listar", "arguments": "{}"},
        }
        with self.assertLogs("servidor", level="WARNING") as registros:
            respuesta = await chat._ejecutar_llamada(llamada, ["archivos"], "agente", "inexistente")
        self.assertIn("workspace", json.loads(respuesta["content"])["error"])
        self.assertIn("workspace_no_encontrado", registros.output[0])

    async def test_errores_de_listado_se_diagnostican_sin_exponer_argumentos(self):
        for argumentos, categoria in (
            ({"ruta": "../privado"}, "ruta_fuera_workspace"),
            ({"ruta": "C:\\privado"}, "ruta_fuera_workspace"),
            ({"workspace": "privado"}, "argumentos_invalidos"),
            ({"ruta": ""}, "ruta_invalida"),
        ):
            llamada = {
                "id": "llamada", "function": {
                    "name": "archivos_listar", "arguments": json.dumps(argumentos),
                },
            }
            with self.subTest(categoria=categoria), self.assertLogs("servidor", level="WARNING") as registros:
                await chat._ejecutar_llamada(llamada, ["archivos"], "agente", "alfa")
            self.assertIn(categoria, registros.output[0])
            self.assertNotIn("privado", registros.output[0])

    async def test_archivos_skill_lista_y_lee_directorio_temporal(self):
        (self.workspace / "nota.txt").write_bytes("primera\nmañana\ntercera\n".encode("utf-8"))
        (self.workspace / "subcarpeta").mkdir()

        estado, listado = await self.solicitud("POST", "/agent/skills/execute", {
            "skill": "archivos", "herramienta": "archivos_listar",
            "argumentos": {}, "workspace_id": "alfa",
        })
        self.assertEqual(estado, 200)
        self.assertEqual(
            listado["resultado"]["entradas"],
            [
                {"nombre": "nota.txt", "tipo": "archivo"},
                {"nombre": "subcarpeta", "tipo": "directorio"},
            ],
        )

        estado, lectura = await self.solicitud("POST", "/agent/skills/execute", {
            "skill": "archivos", "herramienta": "archivos_leer",
            "argumentos": {"ruta": "nota.txt", "linea_inicio": 2, "linea_fin": 2},
            "workspace_id": "alfa",
        })
        self.assertEqual(estado, 200)
        self.assertEqual(lectura["resultado"]["contenido"], "mañana\n")
        self.assertEqual(lectura["resultado"]["total_lineas"], 3)
        self.assertTrue(lectura["resultado"]["truncado"])

        (self.workspace / "subcarpeta" / "nota.txt").write_bytes(b"ruta portable\n")
        estado, lectura = await self.solicitud("POST", "/agent/skills/execute", {
            "skill": "archivos", "herramienta": "archivos_leer",
            "argumentos": {"ruta": "subcarpeta\\nota.txt"},
            "workspace_id": "alfa",
        })
        self.assertEqual(estado, 200)
        self.assertEqual(lectura["resultado"]["contenido"], "ruta portable\n")

        (self.workspace / "muchas-lineas.txt").write_text(
            "".join(f"{numero}\n" for numero in range(501)), encoding="utf-8",
        )
        estado, lectura = await self.solicitud("POST", "/agent/skills/execute", {
            "skill": "archivos", "herramienta": "archivos_leer",
            "argumentos": {"ruta": "muchas-lineas.txt"},
            "workspace_id": "alfa",
        })
        self.assertEqual(estado, 200)
        self.assertEqual(len(lectura["resultado"]["contenido"].splitlines()), 500)
        self.assertEqual(lectura["resultado"]["total_lineas"], 501)
        self.assertTrue(lectura["resultado"]["truncado"])
        estado, lectura = await self.solicitud("POST", "/agent/skills/execute", {
            "skill": "archivos", "herramienta": "archivos_leer",
            "argumentos": {"ruta": "muchas-lineas.txt", "linea_inicio": 501},
            "workspace_id": "alfa",
        })
        self.assertEqual(estado, 200)
        self.assertEqual(lectura["resultado"]["total_lineas"], 501)
        self.assertFalse(lectura["resultado"]["truncado"])

    async def test_archivos_skill_rechaza_rutas_fuera_de_la_raiz(self):
        externo = Path(self.temp.name).parent / (Path(self.temp.name).name + "-externo.txt")
        externo.write_text("secreto\n", encoding="utf-8")
        try:
            estado, error = await self.solicitud("POST", "/agent/skills/execute", {
                "skill": "archivos", "herramienta": "archivos_leer",
                "argumentos": {"ruta": str(externo)},
                "workspace_id": "alfa",
            })
            self.assertEqual(estado, 403)
        finally:
            externo.unlink(missing_ok=True)

    async def test_busquedas_muestran_coincidencias_al_final_de_lineas_largas(self):
        (self.workspace / "largo.txt").write_text(
            "ß" * 300 + "CódigoEnLinea" + "z" * 300 + "\n", encoding="utf-8",
        )
        for herramienta, argumentos in (
            ("archivos_buscar", {"consulta": "códigoenlinea"}),
            ("archivos_grep", {"expresion": "CódigoEnLinea"}),
        ):
            with self.subTest(herramienta=herramienta):
                estado, respuesta = await self.solicitud("POST", "/agent/skills/execute", {
                    "skill": "archivos", "herramienta": herramienta,
                    "argumentos": argumentos, "workspace_id": "alfa",
                })
                self.assertEqual(estado, 200)
                self.assertEqual(len(respuesta["resultado"]["resultados"]), 1)
                texto = respuesta["resultado"]["resultados"][0]["texto"]
                self.assertIn("CódigoEnLinea", texto)
                self.assertTrue(texto.startswith("..."))
                self.assertTrue(texto.endswith("..."))

    async def test_archivos_skill_busca_archivos_y_texto_con_limites(self):
        (self.workspace / "src").mkdir()
        (self.workspace / "root.py").write_text("Hola raíz\n", encoding="utf-8")
        (self.workspace / "src" / "app.py").write_text(
            "print('Hola mundo')\n", encoding="utf-8",
        )
        (self.workspace / "src" / "sub" / "nested").mkdir(parents=True)
        (self.workspace / "src" / "sub" / "nested" / "deep.py").write_text(
            "print('Hola profundo')\n", encoding="utf-8",
        )
        (self.workspace / "src" / "otro.py").write_text("# hola otra\n", encoding="utf-8")
        (self.workspace / "src" / "binario.py").write_bytes(b"\x00hola\n")
        (self.workspace / ".git").mkdir()
        (self.workspace / ".git" / "oculto.py").write_text("# hola oculto\n", encoding="utf-8")

        estado, glob = await self.solicitud("POST", "/agent/skills/execute", {
            "skill": "archivos", "herramienta": "archivos_glob",
            "argumentos": {"patron": r"**\*.py"}, "workspace_id": "alfa",
        })
        self.assertEqual(estado, 200)
        self.assertEqual(glob["resultado"]["patron"], "**/*.py")
        self.assertEqual(
            glob["resultado"]["archivos"],
            ["root.py", "src/app.py", "src/binario.py", "src/otro.py",
             "src/sub/nested/deep.py"],
        )
        self.assertFalse(glob["resultado"]["truncado"])

        estado, glob_subdirectorio = await self.solicitud("POST", "/agent/skills/execute", {
            "skill": "archivos", "herramienta": "archivos_glob",
            "argumentos": {"patron": "src/**/*.py"}, "workspace_id": "alfa",
        })
        self.assertEqual(estado, 200)
        self.assertEqual(
            glob_subdirectorio["resultado"]["archivos"],
            ["src/app.py", "src/binario.py", "src/otro.py",
             "src/sub/nested/deep.py"],
        )

        estado, busqueda = await self.solicitud("POST", "/agent/skills/execute", {
            "skill": "archivos", "herramienta": "archivos_buscar",
            "argumentos": {
                "consulta": "HOLA", "patron": "**/*.py", "limite": 10,
            },
            "workspace_id": "alfa",
        })
        self.assertEqual(estado, 200)
        resultados = busqueda["resultado"]
        self.assertEqual(
            [(item["ruta"], item["linea"]) for item in resultados["resultados"]],
            [("root.py", 1), ("src/app.py", 1), ("src/otro.py", 1),
             ("src/sub/nested/deep.py", 1)],
        )
        self.assertEqual(resultados["archivos_revisados"], 4)
        self.assertEqual(resultados["archivos_omitidos"], 1)
        self.assertFalse(resultados["truncado"])

        estado, limitada = await self.solicitud("POST", "/agent/skills/execute", {
            "skill": "archivos", "herramienta": "archivos_buscar",
            "argumentos": {"consulta": "hola", "patron": "**/*.py", "limite": 1},
            "workspace_id": "alfa",
        })
        self.assertEqual(estado, 200)
        self.assertEqual(len(limitada["resultado"]["resultados"]), 1)
        self.assertTrue(limitada["resultado"]["truncado"])

    async def test_busqueda_aplica_filtro_antes_del_limite_de_archivos(self):
        for numero in range(500):
            (self.workspace / f"{numero:03}.txt").write_text("sin coincidencia", encoding="utf-8")
        (self.workspace / "zz-result.py").write_text("coincidencia", encoding="utf-8")

        estado, respuesta = await self.solicitud("POST", "/agent/skills/execute", {
            "skill": "archivos", "herramienta": "archivos_buscar",
            "argumentos": {"consulta": "coincidencia", "patron": "*.py"},
            "workspace_id": "alfa",
        })

        self.assertEqual(estado, 200)
        self.assertEqual(
            [item["ruta"] for item in respuesta["resultado"]["resultados"]],
            ["zz-result.py"],
        )

    async def test_archivos_skill_busqueda_rechaza_traversal(self):
        for herramienta, argumentos in (
            ("archivos_glob", {"patron": "../**/*.py"}),
            ("archivos_buscar", {"consulta": "secreto", "ruta": "../"}),
            ("archivos_grep", {"expresion": "secreto", "ruta": "../"}),
        ):
            with self.subTest(herramienta=herramienta):
                estado, _ = await self.solicitud("POST", "/agent/skills/execute", {
                    "skill": "archivos", "herramienta": herramienta,
                    "argumentos": argumentos, "workspace_id": "alfa",
                })
                self.assertEqual(estado, 403)

    async def test_archivos_skill_requiere_api_key_configurada(self):
        for herramienta, argumentos in (
            ("archivos_listar", {}),
            ("archivos_glob", {"patron": "*.py"}),
            ("archivos_buscar", {"consulta": "buscar"}),
            ("archivos_grep", {"expresion": "buscar"}),
        ):
            with self.subTest(herramienta=herramienta), patch.object(config, "API_KEY", None):
                estado, _ = await self.solicitud("POST", "/agent/skills/execute", {
                    "skill": "archivos", "herramienta": herramienta,
                    "argumentos": argumentos, "workspace_id": "alfa",
                })
                self.assertEqual(estado, 403)

    async def test_archivos_skill_rechaza_enlaces_fuera_de_la_raiz(self):
        externo = Path(self.temp.name).parent / (Path(self.temp.name).name + "-externo.txt")
        externo.write_text("secreto\n", encoding="utf-8")
        enlace = self.workspace / "enlace.txt"
        try:
            try:
                enlace.symlink_to(externo)
            except (OSError, NotImplementedError):
                self.skipTest("El sistema no permite crear enlaces simbólicos en esta cuenta.")
            estado, error = await self.solicitud("POST", "/agent/skills/execute", {
                "skill": "archivos", "herramienta": "archivos_leer",
                "argumentos": {"ruta": "enlace.txt"},
                "workspace_id": "alfa",
            })
            self.assertEqual(estado, 403)
        finally:
            externo.unlink(missing_ok=True)

    async def test_archivos_skill_selecciona_workspace_por_id(self):
        (self.workspace / "nota.txt").write_text("proyecto alfa", encoding="utf-8")
        (self.workspace_beta / "nota.txt").write_text("proyecto beta", encoding="utf-8")
        estado, respuesta = await self.solicitud("POST", "/agent/skills/execute", {
            "skill": "archivos", "herramienta": "archivos_leer",
            "argumentos": {"ruta": "nota.txt"}, "workspace_id": "beta",
        })
        self.assertEqual(estado, 200)
        self.assertEqual(respuesta["resultado"]["contenido"], "proyecto beta")

        estado, respuesta = await self.solicitud("POST", "/agent/skills/execute", {
            "skill": "archivos", "herramienta": "archivos_leer",
            "argumentos": {"ruta": "nota.txt"}, "workspace_id": "no-registrado",
        })
        self.assertEqual(estado, 404)

    async def test_archivos_grep_aplica_regex_filtro_y_limite(self):
        (self.workspace / "src").mkdir()
        (self.workspace / "src" / "app.py").write_text(
            "def saludo(nombre):\nclass Servicio:\npass\n", encoding="utf-8",
        )
        (self.workspace / "nota.txt").write_text("def ignorada():\n", encoding="utf-8")

        estado, respuesta = await self.solicitud("POST", "/agent/skills/execute", {
            "skill": "archivos",
            "herramienta": "archivos_grep",
            "argumentos": {
                "expresion": r"^(?:def|class)\s+\w+",
                "filtro_glob": "**/*.py",
                "limite": 10,
            },
            "workspace_id": "alfa",
        })

        self.assertEqual(estado, 200)
        resultados = respuesta["resultado"]["resultados"]
        self.assertEqual(
            [(item["ruta"], item["linea"]) for item in resultados],
            [("src/app.py", 1), ("src/app.py", 2)],
        )
        self.assertEqual(respuesta["resultado"]["archivos_revisados"], 1)
        self.assertFalse(respuesta["resultado"]["truncado"])
        self.assertFalse(respuesta["resultado"]["tiempo_agotado"])

        estado, limitada = await self.solicitud("POST", "/agent/skills/execute", {
            "skill": "archivos",
            "herramienta": "archivos_grep",
            "argumentos": {"expresion": r"^(?:def|class)\s+\w+", "limite": 1},
            "workspace_id": "alfa",
        })
        self.assertEqual(estado, 200)
        self.assertTrue(limitada["resultado"]["truncado"])

        estado, _ = await self.solicitud("POST", "/agent/skills/execute", {
            "skill": "archivos",
            "herramienta": "archivos_grep",
            "argumentos": {"expresion": "("},
            "workspace_id": "alfa",
        })
        self.assertEqual(estado, 400)

    async def test_archivos_grep_corta_patron_costoso_por_tiempo(self):
        (self.workspace / "texto.txt").write_text(
            "a" * 20_000 + "!\n", encoding="utf-8",
        )
        with patch.object(skills, "_MAX_TIEMPO_GREP", 0.001):
            estado, respuesta = await self.solicitud("POST", "/agent/skills/execute", {
                "skill": "archivos",
                "herramienta": "archivos_grep",
                "argumentos": {"expresion": "(a+)+$"},
                "workspace_id": "alfa",
            })

        self.assertEqual(estado, 200)
        self.assertTrue(respuesta["resultado"]["tiempo_agotado"])
        self.assertTrue(respuesta["resultado"]["truncado"])

    async def test_web_fetch_lee_html_con_transporte_simulado(self):
        solicitudes = []
        transporte = httpx.MockTransport(
            lambda solicitud: (
                solicitudes.append((
                    solicitud.url.host, solicitud.headers["host"],
                    solicitud.extensions.get("sni_hostname"),
                ))
                or httpx.Response(
                    200,
                    headers={"content-type": "text/html; charset=utf-8"},
                    content=(
                        "<html><body><h1>Título público</h1><p>Texto visible.</p>"
                        "<script>contenido oculto</script></body></html>"
                    ).encode("utf-8"),
                    request=solicitud,
                )
            )
        )
        cliente_httpx = httpx.AsyncClient

        def crear_cliente(*args, **kwargs):
            kwargs["transport"] = transporte
            return cliente_httpx(*args, **kwargs)

        dns_publico = [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443)),
        ]
        with (
            patch.object(skills.socket, "getaddrinfo", return_value=dns_publico),
            patch.object(skills.httpx, "AsyncClient", side_effect=crear_cliente),
        ):
            estado, respuesta = await self.solicitud("POST", "/agent/skills/execute", {
                "skill": "web",
                "herramienta": "web_fetch",
                "argumentos": {"url": "https://example.com/documentacion"},
            })

        self.assertEqual(estado, 200)
        self.assertEqual(solicitudes, [("93.184.216.34", "example.com", "example.com")])
        self.assertEqual(respuesta["resultado"]["content_type"], "text/html")
        self.assertIn("Texto visible.", respuesta["resultado"]["contenido"])
        self.assertNotIn("contenido oculto", respuesta["resultado"]["contenido"])
        self.assertFalse(respuesta["resultado"]["truncado"])

    async def test_web_fetch_rechaza_hosts_no_autorizados_y_redirecciones_privadas(self):
        solicitudes = []
        transporte = httpx.MockTransport(
            lambda solicitud: (
                solicitudes.append(str(solicitud.url))
                or httpx.Response(
                    302,
                    headers={"location": "http://127.0.0.1/admin"},
                    request=solicitud,
                )
            )
        )
        cliente_httpx = httpx.AsyncClient

        def crear_cliente(*args, **kwargs):
            kwargs["transport"] = transporte
            return cliente_httpx(*args, **kwargs)

        dns_publico = [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443)),
        ]
        with (
            patch.object(skills.socket, "getaddrinfo", return_value=dns_publico),
            patch.object(skills.httpx, "AsyncClient", side_effect=crear_cliente),
        ):
            estado, _ = await self.solicitud("POST", "/agent/skills/execute", {
                "skill": "web",
                "herramienta": "web_fetch",
                "argumentos": {"url": "https://unlisted.example/page"},
            })
            self.assertEqual(estado, 403)
            self.assertEqual(solicitudes, [])

            estado, _ = await self.solicitud("POST", "/agent/skills/execute", {
                "skill": "web",
                "herramienta": "web_fetch",
                "argumentos": {"url": "https://example.com/redirect"},
            })

        self.assertEqual(estado, 403)
        self.assertEqual(solicitudes, ["https://93.184.216.34/redirect"])

    async def test_web_fetch_abierto_valida_dns_y_redirecciones(self):
        transporte = httpx.MockTransport(lambda solicitud: httpx.Response(
            302, headers={"location": "http://127.0.0.1/admin"}, request=solicitud,
        ))
        cliente_httpx = httpx.AsyncClient
        solicitudes = []

        def crear_cliente(*args, **kwargs):
            kwargs["transport"] = transporte
            solicitudes.append(True)
            return cliente_httpx(*args, **kwargs)

        dns_publico = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]
        with patch.object(skills.socket, "getaddrinfo", return_value=dns_publico) as dns, patch.object(
            skills.httpx, "AsyncClient", side_effect=crear_cliente,
        ):
            with self.assertRaises(skills.ErrorSkill) as error:
                await skills._web_fetch({"url": "https://publico.example/"}, [])
        self.assertEqual(error.exception.estado, 403)
        self.assertEqual(dns.call_count, 1)
        self.assertEqual(len(solicitudes), 1)

        dns_privado = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.1.1", 443))]
        with patch.object(skills.socket, "getaddrinfo", return_value=dns_privado), patch.object(
            skills.httpx, "AsyncClient", side_effect=crear_cliente,
        ):
            with self.assertRaises(skills.ErrorSkill) as error:
                await skills._web_fetch({"url": "https://privado.example/"}, [])
        self.assertEqual(error.exception.estado, 403)
        self.assertEqual(len(solicitudes), 1)

        for direccion in ("224.0.0.1", "ff02::1", "100.64.0.1"):
            with self.subTest(direccion=direccion):
                with self.assertRaises(skills.ErrorSkill) as error:
                    await skills._validar_destino_web(f"http://[{direccion}]/" if ":" in direccion
                                                       else f"http://{direccion}/", [])
                self.assertEqual(error.exception.estado, 403)

        with patch.object(
            skills.socket, "getaddrinfo", return_value=[*dns_publico, *dns_privado],
        ):
            with self.assertRaises(skills.ErrorSkill) as error:
                await skills._validar_destino_web("https://mixto.example/", [])
            self.assertEqual(error.exception.estado, 403)

    async def test_web_search_consulta_searxng_y_devuelve_fuentes_acotadas(self):
        solicitudes = []
        transporte = httpx.MockTransport(lambda solicitud: (
            solicitudes.append(solicitud)
            or httpx.Response(200, json={"results": [
                {"title": "Fuente uno", "url": "https://uno.example/articulo", "content": "Resumen"},
                {"title": "Inválida", "url": "file:///local"},
                {"title": "Fuente dos", "url": "https://dos.example/", "content": "Detalle"},
            ]}, request=solicitud)
        ))
        cliente_httpx = httpx.AsyncClient

        def crear_cliente(*args, **kwargs):
            kwargs["transport"] = transporte
            return cliente_httpx(*args, **kwargs)

        with patch.object(skills.httpx, "AsyncClient", side_effect=crear_cliente):
            estado, respuesta = await self.solicitud("POST", "/agent/skills/execute", {
                "skill": "web", "herramienta": "web_search",
                "argumentos": {"consulta": "  tema de prueba  ", "limite": 2},
            })
        self.assertEqual(estado, 200)
        self.assertEqual(str(solicitudes[0].url.copy_with(query=None)), "http://searxng.test:8080/search")
        self.assertEqual(solicitudes[0].url.params["q"], "tema de prueba")
        self.assertEqual(solicitudes[0].url.params["format"], "json")
        self.assertEqual(respuesta["resultado"]["omitidos"], 1)
        self.assertEqual(
            [item["url"] for item in respuesta["resultado"]["resultados"]],
            ["https://uno.example/articulo", "https://dos.example/"],
        )

    async def test_chat_ejecuta_web_search_y_entrega_resultados_al_modelo(self):
        agente = Agente("agente", Path("modelo.gguf"), {})
        configuracion = ConfiguracionChat(Path("llama-server.exe"), 8080, 5, (agente,))
        motor = AsyncMock()
        motor.enviar.side_effect = [
            httpx.Response(200, json={"choices": [{
                "finish_reason": "tool_calls",
                "message": {"role": "assistant", "content": None, "tool_calls": [{
                    "id": "busqueda-1", "type": "function",
                    "function": {"name": "web_search", "arguments": '{"consulta":"tema"}'},
                }]},
            }]}),
            httpx.Response(200, json={"choices": [{
                "finish_reason": "stop",
                "message": {"role": "assistant", "content": "Encontré una fuente."},
            }]}),
        ]
        transporte = httpx.MockTransport(lambda solicitud: httpx.Response(
            200, json={"results": [{"title": "Fuente", "url": "https://example.com/"}]},
            request=solicitud,
        ))
        cliente_httpx = httpx.AsyncClient

        def crear_cliente(*args, **kwargs):
            kwargs["transport"] = transporte
            return cliente_httpx(*args, **kwargs)

        with patch("app.servicios.chat.motor", motor), patch(
            "app.servicios.agentes.cargar_configuracion", return_value=configuracion,
        ), patch.object(skills.httpx, "AsyncClient", side_effect=crear_cliente):
            estado, datos = await chat.completar_chat(
                "agente", [{"role": "user", "content": "Investiga"}], False,
                skills_solicitadas=["web"],
            )
        self.assertEqual(estado, 200)
        self.assertEqual(datos["choices"][0]["message"]["content"], "Encontré una fuente.")
        resultado_tool = motor.enviar.await_args.args[1]["messages"][-1]
        self.assertEqual(resultado_tool["role"], "tool")
        self.assertEqual(
            json.loads(resultado_tool["content"])["resultados"][0]["url"],
            "https://example.com/",
        )
        motor.liberar.assert_awaited_once()

    async def test_web_search_informa_configuracion_y_errores_del_proveedor(self):
        with self.assertRaises(skills.ErrorSkill) as error:
            await skills._web_search({"consulta": "prueba"}, None)
        self.assertEqual(error.exception.estado, 503)
        with self.assertRaises(skills.ErrorSkill):
            await skills._web_search({"consulta": "prueba", "limite": 11}, "http://searxng.test")
        cliente_httpx = httpx.AsyncClient

        for respuesta, esperado in (
            (httpx.Response(403), "JSON"),
            (httpx.Response(200, content=b"no json"), "JSON inválido"),
            (httpx.Response(200, json={"results": {}}), "resultados inválidos"),
            (httpx.Response(200, content=b"x" * (skills._MAX_BYTES_RESPUESTA_WEB + 1)), "512 KiB"),
        ):
            with self.subTest(esperado=esperado):
                transporte = httpx.MockTransport(lambda solicitud: respuesta)

                def crear_cliente(*args, **kwargs):
                    kwargs["transport"] = transporte
                    return cliente_httpx(*args, **kwargs)

                with patch.object(skills.httpx, "AsyncClient", side_effect=crear_cliente):
                    with self.assertRaisesRegex(skills.ErrorSkill, esperado):
                        await skills._web_search({"consulta": "prueba"}, "http://searxng.test")

    async def test_web_search_rechaza_url_de_configuracion_con_credenciales(self):
        (self.skills_dir / "web.yaml").write_text(
            "id: web\nnombre: Web\ndescripcion: Web\ninstrucciones: Busca.\n"
            "herramientas: [web_search]\nsearxng_url: 'http://user:pass@searxng.test'\n",
            encoding="utf-8",
        )
        with self.assertLogs("servidor", level="ERROR"):
            with self.assertRaises(skills.ErrorSkill) as error:
                skills.preparar(["web"])
        self.assertEqual(error.exception.estado, 503)

    async def test_web_fetch_limita_el_tamano_de_respuesta(self):
        transporte = httpx.MockTransport(
            lambda solicitud: httpx.Response(
                200,
                headers={"content-type": "text/plain"},
                content=b"x" * (skills._MAX_BYTES_RESPUESTA_WEB + 1),
                request=solicitud,
            )
        )
        cliente_httpx = httpx.AsyncClient

        def crear_cliente(*args, **kwargs):
            kwargs["transport"] = transporte
            return cliente_httpx(*args, **kwargs)

        dns_publico = [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443)),
        ]
        with (
            patch.object(skills.socket, "getaddrinfo", return_value=dns_publico),
            patch.object(skills.httpx, "AsyncClient", side_effect=crear_cliente),
        ):
            estado, _ = await self.solicitud("POST", "/agent/skills/execute", {
                "skill": "web",
                "herramienta": "web_fetch",
                "argumentos": {"url": "https://example.com/grande"},
            })

        self.assertEqual(estado, 413)
