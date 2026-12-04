import copy
import json
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx

from app.servicios.compactacion import ErrorCompactacion, compactar
from app.servicios.configuracion_chat import Agente, ConfiguracionChat, MotorConfig
from app.servicios.motor_chat import ErrorMotor


class CompactacionTests(unittest.IsolatedAsyncioTestCase):
    async def test_fallos_de_resumen_y_tokenizacion_no_mutan_historial(self):
        agente = Agente(
            "agente", Path("modelo.gguf"), {"max_tokens": 128},
            motor=MotorConfig(("--ctx-size", "2000"), ctx_size=2000),
        )
        configuracion = ConfiguracionChat(Path("llama-server.exe"), 8080, 5, (agente,))
        historial = [
            {"role": "user", "content": "Primero"},
            {"role": "assistant", "content": "Respuesta"},
            {"role": "user", "content": "Segundo"},
            {"role": "assistant", "content": "Otra respuesta"},
            {"role": "user", "content": "Último"},
        ]
        casos = ("tokenizacion", "timeout", "json", "rechazo")
        for caso in casos:
            with self.subTest(caso=caso):
                payload = {"messages": copy.deepcopy(historial), "max_tokens": 128}
                original = copy.deepcopy(payload)
                motor = AsyncMock()
                motor.tokenizar.side_effect = (
                    [ErrorMotor("falló el tokenizer", 503)] if caso == "tokenizacion" else [1500, 100]
                )
                respuesta = None
                if caso == "timeout":
                    motor.enviar.side_effect = httpx.ReadTimeout("tiempo agotado")
                elif caso == "json":
                    respuesta = httpx.Response(200, content=b"{")
                    motor.enviar.return_value = respuesta
                elif caso == "rechazo":
                    respuesta = httpx.Response(503, content=b"")
                    motor.enviar.return_value = respuesta
                with patch("app.servicios.compactacion.motor", motor):
                    with self.assertRaises(ErrorCompactacion):
                        await compactar(configuracion, agente, payload)
                self.assertEqual(payload, original)
                if respuesta is not None:
                    self.assertTrue(respuesta.is_closed)

    async def test_mide_resume_y_conserva_los_dos_turnos_mas_recientes(self):
        agente = Agente(
            "agente", Path("modelo.gguf"), {"max_tokens": 128},
            motor=MotorConfig(("--ctx-size", "2000"), ctx_size=2000),
        )
        configuracion = ConfiguracionChat(Path("llama-server.exe"), 8080, 5, (agente,))
        historial = [
            {"role": "system", "content": "Reglas."},
            {"role": "user", "content": "Primer objetivo."},
            {"role": "assistant", "content": "Primera respuesta."},
            {"role": "user", "content": "Segundo objetivo."},
            {"role": "assistant", "content": "Segunda respuesta."},
            {"role": "user", "content": "Pregunta actual."},
        ]
        payload = {"messages": historial, "max_tokens": 128}
        resumen = httpx.Response(200, json={
            "choices": [{
                "message": {
                    "content": json.dumps({"resumen": "Primer objetivo y resultado.", "completo": True}),
                },
            }],
        })
        motor = AsyncMock()
        motor.tokenizar.side_effect = [1500, 100, 300]
        motor.enviar.return_value = resumen
        with patch("app.servicios.compactacion.motor", motor):
            resultado = await compactar(configuracion, agente, payload, umbral=75)

        self.assertIsNotNone(resultado)
        self.assertEqual(resultado.tokens_antes, 1757)
        self.assertLess(resultado.tokens_despues, resultado.tokens_antes)
        self.assertEqual(resultado.mensajes[0], historial[0])
        self.assertIn("Primer objetivo y resultado", resultado.mensajes[1]["content"])
        self.assertEqual(resultado.mensajes[-2:], historial[-2:])
        self.assertEqual(payload["messages"], historial)
        motor.tokenizar.assert_has_awaits(
            [unittest.mock.call(configuracion, unittest.mock.ANY)] * 3,
        )

    async def test_no_compacta_si_no_supera_umbral_y_exige_ctx_size(self):
        agente = Agente(
            "agente", Path("modelo.gguf"), {},
            motor=MotorConfig(("--ctx-size", "4096"), ctx_size=4096),
        )
        configuracion = ConfiguracionChat(Path("llama-server.exe"), 8080, 5, (agente,))
        motor = AsyncMock()
        motor.tokenizar.return_value = 10
        with patch("app.servicios.compactacion.motor", motor):
            self.assertIsNone(await compactar(
                configuracion, agente, {"messages": [{"role": "user", "content": "hola"}]},
            ))
        sin_contexto = Agente("agente", Path("modelo.gguf"), {})
        with self.assertRaisesRegex(ErrorCompactacion, "motor.ctx_size"):
            await compactar(configuracion, sin_contexto, {"messages": []})
