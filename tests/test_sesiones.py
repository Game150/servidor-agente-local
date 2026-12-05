import asyncio
import copy
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx

from app.main import app
from app.servicios import chat, sesiones
from app.servicios.configuracion_chat import Agente, ConfiguracionChat
from unittest.mock import AsyncMock


def respuesta(mensaje, motivo="stop"):
    return 200, {"choices": [{"message": mensaje, "finish_reason": motivo}]}


def llamada(nombre, argumentos, identificador):
    return {"role": "assistant", "content": None, "tool_calls": [{
        "id": identificador, "type": "function",
        "function": {"name": nombre, "arguments": json.dumps(argumentos)},
    }]}


class SesionesTests(unittest.IsolatedAsyncioTestCase):
    async def solicitud(self, metodo, ruta, cuerpo=None):
        entrada = asyncio.Queue()
        entrada.put_nowait({"type": "http.request", "body": json.dumps(cuerpo or {}).encode()})
        enviados = []

        async def send(mensaje):
            enviados.append(mensaje)

        await app.manejar_http({"path": ruta, "method": metodo}, entrada.get, send)
        return enviados[0]["status"], json.loads(enviados[1]["body"])

    async def test_interacciones_invalidas_se_corrigen_sin_interrumpir(self):
        invalida = llamada("preguntar_usuario", {}, "json")
        invalida["tool_calls"][0]["function"]["arguments"] = "{"
        respuestas = [
            respuesta(invalida, "tool_calls"),
            respuesta(llamada("actualizar_plan", {"pasos": [
                {"descripcion": "Revisar", "estado": "terminado"},
            ]}, "plan"), "tool_calls"),
            respuesta(llamada("preguntar_usuario", {"pregunta": ""}, "pregunta"), "tool_calls"),
            respuesta(llamada("preguntar_usuario", {"pregunta": "¿Seguimos?"}, "valida"), "tool_calls"),
        ]
        completar = AsyncMock(side_effect=respuestas)
        with tempfile.TemporaryDirectory() as directorio, patch(
            "app.servicios.sesiones.repositorio",
            sesiones.RepositorioSesiones(Path(directorio) / "sesiones.sqlite3"),
        ) as repo, patch("app.rutas.sesiones.config.API_KEY", "clave"), patch(
            "app.servicios.sesiones.chat.completar_chat", completar,
        ):
            _, creada = await self.solicitud("POST", "/agent/sessions", {"agente": "dev"})
            estado, resultado = await self.solicitud(
                "POST", "/agent/sessions/" + creada["id"] + "/turn", {"mensaje": "Revisa"},
            )
            guardada = repo.obtener(creada["id"])
        self.assertEqual((estado, resultado["estado"]), (200, "esperando"))
        self.assertEqual(resultado["pregunta"]["texto"], "¿Seguimos?")
        self.assertFalse(resultado["plan"])
        errores = [m for m in guardada["mensajes"] if m.get("role") == "tool"]
        self.assertEqual([m["tool_call_id"] for m in errores], ["json", "plan", "pregunta"])
        self.assertTrue(all("inválid" in m["content"] for m in errores))
        self.assertEqual(completar.await_count, 4)

    async def test_interacciones_invalidas_repetidas_respetan_limite(self):
        completar = AsyncMock(return_value=respuesta(
            llamada("preguntar_usuario", {"pregunta": ""}, "invalida"), "tool_calls",
        ))
        with tempfile.TemporaryDirectory() as directorio, patch(
            "app.servicios.sesiones.repositorio",
            sesiones.RepositorioSesiones(Path(directorio) / "sesiones.sqlite3"),
        ) as repo, patch("app.rutas.sesiones.config.API_KEY", "clave"), patch(
            "app.servicios.sesiones.chat.completar_chat", completar,
        ):
            _, creada = await self.solicitud("POST", "/agent/sessions", {"agente": "dev"})
            estado, _ = await self.solicitud(
                "POST", "/agent/sessions/" + creada["id"] + "/turn", {"mensaje": "Revisa"},
            )
            guardada = repo.obtener(creada["id"])
        self.assertEqual(estado, 502)
        self.assertEqual(guardada["estado"], "interrumpida")
        self.assertEqual(completar.await_count, 8)

    async def test_planificacion_no_expone_ni_ejecuta_escritura_en_sesion(self):
        with tempfile.TemporaryDirectory() as directorio:
            repo = sesiones.RepositorioSesiones(Path(directorio) / "sesiones.sqlite3")
            completar = AsyncMock(return_value=respuesta(
                llamada("archivos_crear", {"ruta": "nuevo.txt", "contenido": "hola"}, "x"),
                "tool_calls",
            ))
            with patch("app.servicios.sesiones.repositorio", repo), patch(
                "app.rutas.sesiones.config.API_KEY", "clave",
            ), patch("app.servicios.sesiones.chat.completar_chat", completar), patch(
                "app.servicios.sesiones.edicion_archivos.preparar",
            ) as preparar:
                estado, creada = await self.solicitud("POST", "/agent/sessions", {
                    "agente": "dev", "skills": ["archivos", "web", "memoria"],
                    "workspace_id": "proyecto", "modo": "planificacion",
                })
                self.assertEqual(estado, 201)
                self.assertEqual(creada["modo"], "planificacion")
                estado, _ = await self.solicitud(
                    "POST", "/agent/sessions/" + creada["id"] + "/turn", {"mensaje": "Edita"},
                )
            self.assertEqual(estado, 502)
            self.assertEqual(completar.await_args.kwargs["modo"], "planificacion")
            nombres = [item["function"]["name"] for item in completar.await_args.kwargs["herramientas"]]
            self.assertNotIn("archivos_crear", nombres)
            preparar.assert_not_called()

    async def test_planificacion_rechaza_escritura_incluso_con_json_invalido(self):
        mensaje = llamada("archivos_crear", {}, "x")
        mensaje["tool_calls"][0]["function"]["arguments"] = "{"
        with tempfile.TemporaryDirectory() as directorio, patch(
            "app.servicios.sesiones.repositorio",
            sesiones.RepositorioSesiones(Path(directorio) / "sesiones.sqlite3"),
        ), patch("app.rutas.sesiones.config.API_KEY", "clave"), patch(
            "app.servicios.sesiones.chat.completar_chat",
            new_callable=AsyncMock, return_value=respuesta(mensaje, "tool_calls"),
        ), patch("app.servicios.sesiones.edicion_archivos.preparar") as preparar:
            _, creada = await self.solicitud("POST", "/agent/sessions", {
                "agente": "dev", "skills": ["archivos"], "workspace_id": "proyecto",
                "modo": "planificacion",
            })
            estado, _ = await self.solicitud(
                "POST", "/agent/sessions/" + creada["id"] + "/turn", {"mensaje": "Edita"},
            )
        self.assertEqual(estado, 502)
        preparar.assert_not_called()

    async def test_agente_ofrece_edicion_y_espera_aprobacion(self):
        with tempfile.TemporaryDirectory() as directorio:
            repo = sesiones.RepositorioSesiones(Path(directorio) / "sesiones.sqlite3")
            completar = AsyncMock(return_value=respuesta(
                llamada("archivos_crear", {"ruta": "nuevo.txt", "contenido": "hola"}, "x"),
                "tool_calls",
            ))
            with patch("app.servicios.sesiones.repositorio", repo), patch(
                "app.rutas.sesiones.config.API_KEY", "clave",
            ), patch("app.servicios.sesiones.chat.completar_chat", completar), patch(
                "app.servicios.sesiones.edicion_archivos.preparar",
                return_value={"id": "p", "ruta": "nuevo.txt", "operacion": "crear", "diff": "+hola"},
            ), patch("app.servicios.sesiones.edicion_archivos.aplicar") as aplicar:
                estado, creada = await self.solicitud("POST", "/agent/sessions", {
                    "agente": "dev", "skills": ["archivos", "web", "memoria"],
                    "workspace_id": "proyecto", "modo": "agente",
                })
                self.assertEqual(estado, 201)
                estado, resultado = await self.solicitud(
                    "POST", "/agent/sessions/" + creada["id"] + "/turn", {"mensaje": "Edita"},
                )
            self.assertEqual((estado, resultado["estado"]), (200, "aprobacion"))
            nombres = [item["function"]["name"] for item in completar.await_args.kwargs["herramientas"]]
            self.assertIn("archivos_crear", nombres)
            aplicar.assert_not_called()

    async def test_pregunta_plan_y_resultados_persisten_y_se_reanudan(self):
        with tempfile.TemporaryDirectory() as directorio:
            ruta = Path(directorio) / "sesiones.sqlite3"
            repo = sesiones.RepositorioSesiones(ruta)
            peticiones = []

            async def completar(agente, mensajes, stream, **opciones):
                peticiones.append(list(mensajes))
                if len(peticiones) == 1:
                    await opciones["registrar_herramienta"](llamada("archivos_leer", {}, "archivo"))
                    await opciones["registrar_herramienta"]({
                        "role": "tool", "tool_call_id": "archivo", "content": "contenido encontrado",
                    })
                    return respuesta(llamada("actualizar_plan", {"pasos": [
                        {"descripcion": "Revisar", "estado": "en_curso"},
                    ]}, "plan"), "tool_calls")
                if len(peticiones) == 2:
                    return respuesta(llamada("preguntar_usuario", {"pregunta": "¿Qué opción?"}, "pregunta"), "tool_calls")
                return respuesta({"role": "assistant", "content": "Continué con tu opción."})

            with patch("app.servicios.sesiones.repositorio", repo), patch(
                "app.rutas.sesiones.config.API_KEY", "clave",
            ), patch("app.servicios.sesiones.chat.completar_chat", side_effect=completar):
                estado, creada = await self.solicitud("POST", "/agent/sessions", {"agente": "dev"})
                self.assertEqual(estado, 201)
                ruta_sesion = "/agent/sessions/" + creada["id"]
                estado, pendiente = await self.solicitud("POST", ruta_sesion + "/turn", {"mensaje": "Haz la tarea"})
                self.assertEqual(estado, 200)
                self.assertEqual(pendiente["estado"], "esperando")
                self.assertEqual(pendiente["pregunta"]["texto"], "¿Qué opción?")
                self.assertEqual(pendiente["plan"][0]["estado"], "en_curso")

                with patch("app.servicios.sesiones.repositorio", sesiones.RepositorioSesiones(ruta)):
                    estado, guardada = await self.solicitud("GET", ruta_sesion)
                    self.assertEqual(estado, 200)
                    self.assertIn("contenido encontrado", [m.get("content") for m in guardada["mensajes"]])
                    estado, final = await self.solicitud("POST", ruta_sesion + "/turn", {"mensaje": "Opción A"})

                self.assertEqual(estado, 200)
                self.assertEqual(final["estado"], "lista")
                self.assertIsNone(final["pregunta"])
                self.assertEqual(final["mensajes"][-2], {
                    "role": "tool", "tool_call_id": "pregunta", "content": "Opción A",
                })
                self.assertEqual(final["mensajes"][-1]["content"], "Continué con tu opción.")
                self.assertIn("contenido encontrado", [m.get("content") for m in peticiones[-1]])
                self.assertEqual((await self.solicitud("DELETE", ruta_sesion))[0], 200)

    async def test_fallo_no_repite_automaticamente_y_turnos_concurrentes_se_rechazan(self):
        with tempfile.TemporaryDirectory() as directorio:
            repo = sesiones.RepositorioSesiones(Path(directorio) / "sesiones.sqlite3")
            iniciada = asyncio.Event()
            terminar = asyncio.Event()

            async def completar(*args, **kwargs):
                iniciada.set()
                await terminar.wait()
                raise sesiones.ErrorSesion(502, "Fallo del modelo.")

            with patch("app.servicios.sesiones.repositorio", repo), patch(
                "app.rutas.sesiones.config.API_KEY", "clave",
            ), patch("app.servicios.sesiones.chat.completar_chat", side_effect=completar):
                _, creada = await self.solicitud("POST", "/agent/sessions", {"agente": "dev"})
                ruta = "/agent/sessions/" + creada["id"]
                primera = asyncio.create_task(self.solicitud("POST", ruta + "/turn", {"mensaje": "uno"}))
                await iniciada.wait()
                self.assertEqual((await self.solicitud("POST", ruta + "/turn", {"mensaje": "dos"}))[0], 409)
                self.assertEqual((await self.solicitud("DELETE", ruta))[0], 409)
                terminar.set()
                self.assertEqual((await primera)[0], 502)
                _, guardada = await self.solicitud("GET", ruta)
                self.assertEqual(guardada["estado"], "interrumpida")
                self.assertEqual((await self.solicitud("POST", ruta + "/turn", {"mensaje": "otra vez"}))[0], 409)

    async def test_sesion_requiere_clave_y_valida_entrada(self):
        with patch("app.rutas.sesiones.config.API_KEY", None):
            self.assertEqual((await self.solicitud("POST", "/agent/sessions", {"agente": "dev"}))[0], 403)
        with patch("app.rutas.sesiones.config.API_KEY", "clave"):
            self.assertEqual((await self.solicitud("POST", "/agent/sessions", {"agente": "", "skills": []}))[0], 400)

    async def test_reinicio_marca_ejecucion_incierta_sin_repetirla(self):
        with tempfile.TemporaryDirectory() as directorio:
            repo = sesiones.RepositorioSesiones(Path(directorio) / "sesiones.sqlite3")
            datos = {"agente": "dev", "mensajes": [], "pregunta": None}
            creada = repo.crear(datos)
            repo.reclamar(creada["id"], "Trabaja")
            with patch("app.servicios.sesiones.EJECUTOR", "otro-proceso"):
                self.assertEqual(repo.obtener(creada["id"])["estado"], "interrumpida")
                with self.assertRaises(sesiones.ErrorSesion):
                    repo.reclamar(creada["id"], "No repetir")

    async def test_chat_registra_herramientas_reales_antes_de_la_pregunta(self):
        agente = Agente("agente", Path("modelo.gguf"), {})
        catalogo = ConfiguracionChat(Path("llama-server.exe"), 8080, 5, (agente,))
        motor = AsyncMock()
        motor.enviar.side_effect = [
            httpx.Response(200, json=respuesta(llamada("archivos_leer", {}, "archivo"), "tool_calls")[1]),
            httpx.Response(200, json=respuesta(llamada("preguntar_usuario", {"pregunta": "¿Seguimos?"}, "q"), "tool_calls")[1]),
        ]
        tool = {"type": "function", "function": {"name": "archivos_leer", "parameters": {"type": "object"}}}
        registrar = AsyncMock()
        with patch("app.servicios.chat.motor", motor), patch(
            "app.servicios.chat.cargar_catalogo", return_value=catalogo,
        ), patch("app.servicios.chat.servicio_skills.preparar", return_value=("", [tool])), patch(
            "app.servicios.chat.servicio_skills.resolver_workspace",
        ), patch("app.servicios.chat.config_general.API_KEY", "clave"), patch(
            "app.servicios.chat.servicio_skills.obtener", return_value={"herramientas": ["archivos_leer"]},
        ), patch("app.servicios.chat.servicio_skills.ejecutar", new_callable=AsyncMock, return_value={"texto": "hallazgo"}):
            _, datos = await chat.completar_chat(
                "agente", [{"role": "user", "content": "Revisa"}], False,
                herramientas=sesiones.HERRAMIENTAS, skills_solicitadas=["archivos"],
                workspace_id="proyecto", registrar_herramienta=registrar,
            )
        self.assertEqual(datos["choices"][0]["message"]["tool_calls"][0]["id"], "q")
        self.assertEqual(registrar.await_count, 2)
        self.assertIn("hallazgo", registrar.await_args_list[1].args[0]["content"])

    async def test_api_completa_preserva_herramienta_al_responder_pregunta(self):
        agente = Agente("agente", Path("modelo.gguf"), {})
        catalogo = ConfiguracionChat(Path("llama-server.exe"), 8080, 5, (agente,))
        historial_motor = []
        salidas = iter([
            respuesta(llamada("archivos_leer", {}, "archivo"), "tool_calls")[1],
            respuesta(llamada("preguntar_usuario", {"pregunta": "¿Seguimos?"}, "q"), "tool_calls")[1],
            respuesta({"role": "assistant", "content": "Sí, continué."})[1],
        ])

        async def enviar(_catalogo, payload):
            historial_motor.append(copy.deepcopy(payload["messages"]))
            return httpx.Response(200, json=next(salidas))

        motor = AsyncMock()
        motor.enviar.side_effect = enviar
        tool = {"type": "function", "function": {"name": "archivos_leer", "parameters": {"type": "object"}}}
        with tempfile.TemporaryDirectory() as directorio, patch(
            "app.servicios.sesiones.repositorio", sesiones.RepositorioSesiones(Path(directorio) / "s.sqlite3"),
        ), patch("app.rutas.sesiones.config.API_KEY", "clave"), patch(
            "app.servicios.chat.motor", motor,
        ), patch("app.servicios.chat.cargar_catalogo", return_value=catalogo), patch(
            "app.servicios.chat.servicio_skills.preparar", return_value=("", [tool]),
        ), patch("app.servicios.chat.servicio_skills.resolver_workspace"), patch(
            "app.servicios.chat.servicio_skills.obtener", return_value={"herramientas": ["archivos_leer"]},
        ), patch(
            "app.servicios.chat.servicio_skills.ejecutar", new_callable=AsyncMock, return_value={"texto": "hallazgo"},
        ):
            _, creada = await self.solicitud("POST", "/agent/sessions", {
                "agente": "agente", "skills": ["archivos"], "workspace_id": "proyecto",
            })
            ruta = "/agent/sessions/" + creada["id"] + "/turn"
            estado, pendiente = await self.solicitud("POST", ruta, {"mensaje": "Revisa"})
            self.assertEqual((estado, pendiente["estado"]), (200, "esperando"))
            estado, final = await self.solicitud("POST", ruta, {"mensaje": "Sí"})
            self.assertEqual((estado, final["estado"]), (200, "lista"))
        ultimo_historial = historial_motor[-1]
        self.assertTrue(any("hallazgo" in str(m.get("content")) for m in ultimo_historial))
        self.assertIn({"role": "tool", "tool_call_id": "q", "content": "Sí"}, ultimo_historial)

    async def test_cambio_requiere_aprobacion_explicita_y_no_admite_repeticion(self):
        with tempfile.TemporaryDirectory() as directorio:
            repo = sesiones.RepositorioSesiones(Path(directorio) / "sesiones.sqlite3")
            propuesta = {
                "id": "cambio", "operacion": "crear", "ruta": "nuevo.txt",
                "diff": "+hola\n", "contenido_nuevo": "hola\n",
            }
            respuestas = [
                respuesta(llamada("archivos_crear", {"ruta": "nuevo.txt", "contenido": "hola\n"}, "crear"), "tool_calls"),
                respuesta({"role": "assistant", "content": "Terminado."}),
            ]
            aplicar = unittest.mock.Mock()
            with patch("app.servicios.sesiones.repositorio", repo), patch(
                "app.rutas.sesiones.config.API_KEY", "clave",
            ), patch("app.servicios.sesiones.chat.completar_chat", new_callable=AsyncMock, side_effect=respuestas), patch(
                "app.servicios.edicion_archivos.preparar", return_value=propuesta,
            ), patch("app.servicios.edicion_archivos.aplicar", aplicar):
                _, creada = await self.solicitud("POST", "/agent/sessions", {
                    "agente": "dev", "skills": ["archivos"], "workspace_id": "proyecto",
                })
                ruta = "/agent/sessions/" + creada["id"]
                estado, pendiente = await self.solicitud("POST", ruta + "/turn", {"mensaje": "Crea un archivo"})
                self.assertEqual((estado, pendiente["estado"]), (200, "aprobacion"))
                self.assertEqual(pendiente["aprobacion"]["diff"], "+hola\n")
                aplicar.assert_not_called()
                self.assertEqual((await self.solicitud("POST", ruta + "/turn", {"mensaje": "sí"}))[0], 409)
                self.assertEqual((await self.solicitud("POST", ruta + "/approval", {
                    "id": "otro", "aprobada": True,
                }))[0], 409)
                aplicar.assert_not_called()
                estado, final = await self.solicitud("POST", ruta + "/approval", {
                    "id": "cambio", "aprobada": True,
                })
                self.assertEqual((estado, final["estado"]), (200, "lista"))
                aplicar.assert_called_once()
                self.assertIn("aplicó correctamente", final["mensajes"][-2]["content"])
                self.assertEqual((await self.solicitud("POST", ruta + "/approval", {
                    "id": "cambio", "aprobada": True,
                }))[0], 409)
                aplicar.assert_called_once()

    async def test_rechazar_cambio_no_escribe_y_continua(self):
        with tempfile.TemporaryDirectory() as directorio:
            repo = sesiones.RepositorioSesiones(Path(directorio) / "sesiones.sqlite3")
            propuesta = {"id": "c", "operacion": "editar", "ruta": "x", "diff": "-a\n+b\n"}
            respuestas = [
                respuesta(llamada("archivos_editar", {
                    "ruta": "x", "texto_antiguo": "a", "texto_nuevo": "b",
                }, "editar"), "tool_calls"),
                respuesta({"role": "assistant", "content": "No realicé cambios."}),
            ]
            with patch("app.servicios.sesiones.repositorio", repo), patch(
                "app.rutas.sesiones.config.API_KEY", "clave",
            ), patch("app.servicios.sesiones.chat.completar_chat", new_callable=AsyncMock, side_effect=respuestas), patch(
                "app.servicios.edicion_archivos.preparar", return_value=propuesta,
            ), patch("app.servicios.edicion_archivos.aplicar") as aplicar:
                _, creada = await self.solicitud("POST", "/agent/sessions", {
                    "agente": "dev", "skills": ["archivos"], "workspace_id": "proyecto",
                })
                ruta = "/agent/sessions/" + creada["id"]
                await self.solicitud("POST", ruta + "/turn", {"mensaje": "Edita"})
                _, final = await self.solicitud("POST", ruta + "/approval", {"id": "c", "aprobada": False})
                aplicar.assert_not_called()
                self.assertIn("rechazó", final["mensajes"][-2]["content"])

    @unittest.skipUnless(
        os.name == "nt" or (os.name == "posix" and hasattr(os, "O_NOFOLLOW")),
        "Requiere Windows o POSIX con O_NOFOLLOW",
    )
    async def test_aprobacion_real_crea_archivo_y_reanuda_modelo(self):
        with tempfile.TemporaryDirectory() as directorio:
            raiz = Path(directorio)
            workspace = raiz / "workspace"
            workspace.mkdir()
            repo = sesiones.RepositorioSesiones(raiz / "sesiones.sqlite3")
            respuestas = [
                respuesta(llamada("archivos_crear", {
                    "ruta": "nota.txt", "contenido": "hola\n",
                }, "crear"), "tool_calls"),
                respuesta({"role": "assistant", "content": "Archivo creado."}),
            ]
            with patch("app.servicios.sesiones.repositorio", repo), patch(
                "app.rutas.sesiones.config.API_KEY", "clave",
            ), patch("app.servicios.sesiones.chat.completar_chat", new_callable=AsyncMock, side_effect=respuestas), patch(
                "app.servicios.edicion_archivos.skills.preparar",
            ), patch(
                "app.servicios.edicion_archivos.skills.resolver_workspace",
                return_value=SimpleNamespace(ruta=workspace),
            ):
                _, creada = await self.solicitud("POST", "/agent/sessions", {
                    "agente": "dev", "skills": ["archivos"], "workspace_id": "proyecto",
                })
                ruta = "/agent/sessions/" + creada["id"]
                _, pendiente = await self.solicitud("POST", ruta + "/turn", {"mensaje": "Crea nota"})
                archivo = workspace / "nota.txt"
                self.assertFalse(archivo.exists())
                self.assertIn("+hola", pendiente["aprobacion"]["diff"])
                estado, final = await self.solicitud("POST", ruta + "/approval", {
                    "id": pendiente["aprobacion"]["id"], "aprobada": True,
                })
                self.assertEqual((estado, final["estado"]), (200, "lista"))
                self.assertEqual(archivo.read_text(encoding="utf-8"), "hola\n")
