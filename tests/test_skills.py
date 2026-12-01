import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from app.main import app
from app.nucleo import config
from app.servicios.memoria import RepositorioMemoria
from app.servicios import skills


class SkillsTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.raiz = Path(self.temp.name)
        self.skills_dir = self.raiz / "skills"
        self.skills_dir.mkdir()
        (self.skills_dir / "memoria.yaml").write_text(
            "id: memoria\nnombre: Memoria\n"
            "descripcion: Acceso a la memoria.\n"
            "instrucciones: Guarda recuerdos solo cuando se solicite.\n"
            "herramientas: [memoria_buscar, memoria_guardar]\n"
            "habilitada: true\n",
            encoding="utf-8",
        )
        self.patches = [
            patch.object(config, "SKILLS_DIR", self.skills_dir),
            patch.object(config, "DATA_DIR", self.raiz / "data"),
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
        self.assertEqual(datos["skills"][0]["id"], "memoria")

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
