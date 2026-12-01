import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.main import app
from app.servicios.memoria import RepositorioMemoria


class MemoriaTests(unittest.IsolatedAsyncioTestCase):
    async def solicitud(self, metodo, ruta, cuerpo=None, query=b""):
        mensajes = []
        if cuerpo is not None:
            mensajes.append({
                "type": "http.request",
                "body": json.dumps(cuerpo, ensure_ascii=False).encode("utf-8"),
            })
        entrada = asyncio.Queue()
        for mensaje in mensajes:
            entrada.put_nowait(mensaje)
        enviados = []

        async def send(mensaje):
            enviados.append(mensaje)

        scope = {"path": ruta, "method": metodo, "query_string": query}
        await app.manejar_http(scope, entrada.get, send)
        return enviados[0]["status"], json.loads(enviados[1]["body"])

    async def test_ciclo_crud_y_busqueda_textual_por_agente(self):
        with tempfile.TemporaryDirectory() as directorio:
            repo = RepositorioMemoria(Path(directorio) / "memoria.sqlite3")
            with patch("app.rutas.memoria.servicio.repositorio", repo):
                estado, recuerdo = await self.solicitud("POST", "/agent/memory", {
                    "agente": "dev", "contenido": "Usar SQLite para persistir recuerdos.",
                    "tipo": "largo", "metadatos": {"origen": "preferencia"},
                })
                self.assertEqual(estado, 201)
                identificador = recuerdo["id"]

                estado, resultados = await self.solicitud(
                    "POST", "/agent/memory/search",
                    {"agente": "dev", "consulta": "sqlite recuerdos"},
                )
                self.assertEqual(estado, 200)
                self.assertEqual(resultados["total"], 1)
                self.assertEqual(resultados["resultados"][0]["id"], identificador)
                self.assertEqual(resultados["busqueda"], "textual")

                estado, actualizado = await self.solicitud(
                    "PATCH", f"/agent/memory/{identificador}",
                    {"contenido": "Preferencia: SQLite y memoria local."},
                )
                self.assertEqual(estado, 200)
                self.assertIn("Preferencia", actualizado["contenido"])

                estado, listado = await self.solicitud(
                    "GET", "/agent/memory", query=b"agente=dev&tipo=largo",
                )
                self.assertEqual(estado, 200)
                self.assertEqual(listado["total"], 1)

                self.assertEqual(
                    await self.solicitud("DELETE", f"/agent/memory/{identificador}"),
                    (200, {"eliminado": True, "id": identificador}),
                )
                self.assertEqual(
                    (await self.solicitud("GET", f"/agent/memory/{identificador}"))[0], 404,
                )

    async def test_rechaza_entradas_invalidas_sin_escribir(self):
        with tempfile.TemporaryDirectory() as directorio:
            repo = RepositorioMemoria(Path(directorio) / "memoria.sqlite3")
            with patch("app.rutas.memoria.servicio.repositorio", repo):
                estado, error = await self.solicitud(
                    "POST", "/agent/memory", {"contenido": " ", "tipo": "infinito"},
                )
                self.assertEqual(estado, 400)
                self.assertIn("contenido", error["error"]["message"])
                self.assertEqual(repo.listar("default", None, 50, 0), [])
