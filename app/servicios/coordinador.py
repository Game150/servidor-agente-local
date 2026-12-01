"""Coordina solicitudes concurrentes y cambios del modelo activo."""
import asyncio


class Coordinador:
    """Permite compartir el modelo activo sin cambiarlo durante respuestas en curso."""

    def __init__(self, motor):
        self._motor = motor
        self._condicion = asyncio.Condition()
        self._activas = 0
        self._cambiando = False

    async def reservar(self, configuracion, agente):
        """Prepara el agente y reserva una solicitud compatible con el modelo activo."""
        async with self._condicion:
            while self._cambiando:
                await self._condicion.wait()
            if self._motor.es_compatible(configuracion, agente):
                self._activas += 1
                return

            self._cambiando = True
            try:
                await self._condicion.wait_for(lambda: self._activas == 0)
                await self._motor.preparar(configuracion, agente)
                self._activas += 1
            finally:
                self._cambiando = False
                self._condicion.notify_all()

    async def liberar(self):
        """Libera una reserva y despierta cambios de modelo que estén esperando."""
        async with self._condicion:
            if self._activas < 1:
                raise RuntimeError("No hay una solicitud activa para liberar.")
            self._activas -= 1
            self._condicion.notify_all()

    async def detener(self):
        """Bloquea nuevas reservas, espera las activas y detiene el motor."""
        async with self._condicion:
            while self._cambiando:
                await self._condicion.wait()
            self._cambiando = True
            try:
                await self._condicion.wait_for(lambda: self._activas == 0)
                estaba_activo = self._motor.estado()["activo"]
                await self._motor._detener()
                return estaba_activo
            finally:
                self._cambiando = False
                self._condicion.notify_all()
