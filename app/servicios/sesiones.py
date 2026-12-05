"""Sesiones explícitas y persistentes para el ciclo interactivo del agente."""
import asyncio
import json
import sqlite3
import uuid
from contextlib import closing
from datetime import datetime, timezone

from app.nucleo import config
from app.nucleo.registro import logger
from app.servicios import chat, edicion_archivos

EJECUTOR = uuid.uuid4().hex


class ErrorSesion(Exception):
    def __init__(self, estado, mensaje):
        super().__init__(mensaje)
        self.estado = estado


class RepositorioSesiones:
    def __init__(self, ruta):
        self.ruta = ruta

    def _conexion(self):
        self.ruta.parent.mkdir(parents=True, exist_ok=True)
        conexion = sqlite3.connect(self.ruta, timeout=5)
        conexion.row_factory = sqlite3.Row
        conexion.execute(
            "CREATE TABLE IF NOT EXISTS sesiones ("
            "id TEXT PRIMARY KEY, estado TEXT NOT NULL, datos TEXT NOT NULL, actualizado TEXT NOT NULL)"
        )
        for fila in conexion.execute("SELECT id, datos FROM sesiones WHERE estado='ejecutando'"):
            if json.loads(fila["datos"]).get("ejecutor") != EJECUTOR:
                conexion.execute(
                    "UPDATE sesiones SET estado='interrumpida' WHERE id=? AND estado='ejecutando'",
                    (fila["id"],),
                )
        conexion.commit()
        return conexion

    @staticmethod
    def _fila(fila):
        if fila is None:
            return None
        datos = json.loads(fila["datos"])
        return {**datos, "id": fila["id"], "estado": fila["estado"], "actualizado": fila["actualizado"]}

    def crear(self, datos):
        identificador = uuid.uuid4().hex
        ahora = datetime.now(timezone.utc).isoformat()
        with closing(self._conexion()) as conexion, conexion:
            conexion.execute(
                "INSERT INTO sesiones VALUES (?, ?, ?, ?)",
                (identificador, "lista", json.dumps(datos, ensure_ascii=False), ahora),
            )
            return self._fila(conexion.execute(
                "SELECT * FROM sesiones WHERE id=?", (identificador,),
            ).fetchone())

    def obtener(self, identificador):
        with closing(self._conexion()) as conexion, conexion:
            return self._fila(conexion.execute(
                "SELECT * FROM sesiones WHERE id=?", (identificador,),
            ).fetchone())

    def listar(self):
        with closing(self._conexion()) as conexion, conexion:
            filas = conexion.execute(
                "SELECT * FROM sesiones ORDER BY actualizado DESC LIMIT 100",
            ).fetchall()
            return [
                {clave: sesion[clave] for clave in ("id", "agente", "estado", "actualizado")}
                for sesion in map(self._fila, filas)
            ]

    def reclamar(self, identificador, texto):
        with closing(self._conexion()) as conexion, conexion:
            conexion.execute("BEGIN IMMEDIATE")
            sesion = self._fila(conexion.execute(
                "SELECT * FROM sesiones WHERE id=?", (identificador,),
            ).fetchone())
            if sesion is None:
                raise ErrorSesion(404, "No existe la sesión.")
            if sesion["estado"] not in ("lista", "esperando"):
                raise ErrorSesion(409, "La sesión está ejecutándose o fue interrumpida; no se reintentará automáticamente.")
            if sesion["estado"] == "esperando":
                sesion["mensajes"].append({
                    "role": "tool", "tool_call_id": sesion["pregunta"]["id"], "content": texto,
                })
                sesion["pregunta"] = None
            else:
                sesion["mensajes"].append({"role": "user", "content": texto})
            sesion["ejecutor"] = EJECUTOR
            self._guardar(conexion, sesion, "ejecutando")
            sesion["estado"] = "ejecutando"
            return sesion

    def reclamar_aprobacion(self, identificador, propuesta_id):
        with closing(self._conexion()) as conexion, conexion:
            conexion.execute("BEGIN IMMEDIATE")
            sesion = self._fila(conexion.execute(
                "SELECT * FROM sesiones WHERE id=?", (identificador,),
            ).fetchone())
            if sesion is None:
                raise ErrorSesion(404, "No existe la sesión.")
            propuesta = sesion.get("aprobacion")
            if (
                sesion["estado"] != "aprobacion" or not isinstance(propuesta, dict)
                or propuesta.get("id") != propuesta_id
            ):
                raise ErrorSesion(409, "La propuesta ya no está pendiente o no coincide.")
            sesion["ejecutor"] = EJECUTOR
            self._guardar(conexion, sesion, "ejecutando")
            sesion["estado"] = "ejecutando"
            return sesion

    def _guardar(self, conexion, sesion, estado):
        datos = {k: v for k, v in sesion.items() if k not in ("id", "estado", "actualizado")}
        conexion.execute(
            "UPDATE sesiones SET estado=?, datos=?, actualizado=? WHERE id=?",
            (estado, json.dumps(datos, ensure_ascii=False), datetime.now(timezone.utc).isoformat(), sesion["id"]),
        )

    def guardar(self, sesion, estado):
        with closing(self._conexion()) as conexion, conexion:
            self._guardar(conexion, sesion, estado)

    def eliminar(self, identificador):
        with closing(self._conexion()) as conexion, conexion:
            cursor = conexion.execute(
                "DELETE FROM sesiones WHERE id=? AND estado != 'ejecutando'", (identificador,),
            )
            if cursor.rowcount:
                return True
            if conexion.execute("SELECT 1 FROM sesiones WHERE id=?", (identificador,)).fetchone():
                raise ErrorSesion(409, "No se puede eliminar una sesión en ejecución.")
            return False


repositorio = RepositorioSesiones(config.DATA_DIR / "sesiones.sqlite3")


async def ejecutar(operacion, *argumentos):
    try:
        return await asyncio.to_thread(getattr(repositorio, operacion), *argumentos)
    except (sqlite3.Error, OSError, json.JSONDecodeError) as fallo:
        logger.exception("No se pudo acceder al almacenamiento de sesiones.")
        raise ErrorSesion(503, "No se pudo acceder al almacenamiento de sesiones.") from fallo


HERRAMIENTAS = [
    {"type": "function", "function": {
        "name": "preguntar_usuario",
        "description": "Pausa la tarea para preguntar un dato necesario al usuario.",
        "parameters": {
            "type": "object", "properties": {"pregunta": {"type": "string", "minLength": 1, "maxLength": 4000}},
            "required": ["pregunta"],
        },
    }},
    {"type": "function", "function": {
        "name": "actualizar_plan",
        "description": "Publica o actualiza el plan de una tarea con varios pasos.",
        "parameters": {
            "type": "object",
            "properties": {"pasos": {"type": "array", "maxItems": 20, "items": {
                "type": "object",
                "properties": {
                    "descripcion": {"type": "string", "minLength": 1, "maxLength": 500},
                    "estado": {"type": "string", "enum": ["pendiente", "en_curso", "completado"]},
                },
                "required": ["descripcion", "estado"],
            }}},
            "required": ["pasos"],
        },
    }},
]

HERRAMIENTAS_ESCRITURA = [
    {"type": "function", "function": {
        "name": "archivos_crear",
        "description": "Propone crear un archivo UTF-8 nuevo; requiere aprobación del usuario.",
        "parameters": {
            "type": "object",
            "properties": {"ruta": {"type": "string"}, "contenido": {"type": "string"}},
            "required": ["ruta", "contenido"], "additionalProperties": False,
        },
    }},
    {"type": "function", "function": {
        "name": "archivos_editar",
        "description": "Propone sustituir una coincidencia exacta y única; requiere aprobación del usuario.",
        "parameters": {
            "type": "object",
            "properties": {
                "ruta": {"type": "string"}, "texto_antiguo": {"type": "string"},
                "texto_nuevo": {"type": "string"},
            },
            "required": ["ruta", "texto_antiguo", "texto_nuevo"], "additionalProperties": False,
        },
    }},
]

INSTRUCCIONES = (
    "Para tareas con varios pasos, usa actualizar_plan para mostrar y actualizar el avance. "
    "Si necesitas una respuesta del usuario antes de continuar, usa preguntar_usuario. "
    "Solicita solo una herramienta por llamada y no inventes resultados. "
)


def _identidad_llamada(llamada):
    try:
        funcion = llamada["function"]
        identificador = llamada["id"]
        nombre = funcion["name"]
        if (
            not isinstance(identificador, str) or not identificador
            or not isinstance(nombre, str) or not nombre
        ):
            raise ValueError
        return identificador, nombre
    except (KeyError, TypeError, ValueError) as fallo:
        raise ErrorSesion(502, "El modelo devolvió una llamada de herramienta inválida.") from fallo


async def continuar(identificador, texto):
    sesion = await ejecutar("reclamar", identificador, texto)
    return await _procesar(sesion)


async def decidir_cambio(identificador, propuesta_id, aprobada):
    sesion = await ejecutar("reclamar_aprobacion", identificador, propuesta_id)
    propuesta = sesion["aprobacion"]
    guardada = False
    try:
        if aprobada:
            try:
                await asyncio.to_thread(edicion_archivos.aplicar, sesion["workspace_id"], propuesta)
            except edicion_archivos.ErrorEdicion as fallo:
                raise ErrorSesion(fallo.estado, str(fallo)) from fallo
            logger.info("Cambio de archivo aprobado y aplicado en sesión %s.", identificador)
            resultado = "El cambio aprobado se aplicó correctamente."
        else:
            logger.info("Cambio de archivo rechazado en sesión %s.", identificador)
            resultado = "El usuario rechazó el cambio; no se modificó ningún archivo."
        sesion["mensajes"].append({
            "role": "tool", "tool_call_id": propuesta["llamada_id"], "content": resultado,
        })
        sesion["aprobacion"] = None
        await ejecutar("guardar", sesion, "ejecutando")
        guardada = True
    finally:
        if not guardada:
            await asyncio.shield(ejecutar("guardar", sesion, "interrumpida"))
    return await _procesar(sesion)


async def _procesar(sesion):
    identificador = sesion["id"]
    finalizada = False

    async def registrar(mensaje):
        sesion["mensajes"].append(mensaje)
        await ejecutar("guardar", sesion, "ejecutando")

    async def informar_error(mensaje, llamada_id, nombre, error):
        logger.warning("Argumentos inválidos de herramienta de sesión: sesión=%s herramienta=%s.", identificador, nombre)
        sesion["mensajes"].extend([mensaje, {
            "role": "tool", "tool_call_id": llamada_id, "content": error,
        }])
        await ejecutar("guardar", sesion, "ejecutando")

    try:
        for _ in range(8):
            escritura = (
                isinstance(sesion["skills"], list) and "archivos" in sesion["skills"]
                and bool(sesion["workspace_id"])
                and sesion.get("modo") != "planificacion"
            )
            instrucciones = INSTRUCCIONES
            if escritura:
                instrucciones += "Para escribir usa archivos_crear o archivos_editar; cada cambio requiere aprobación."
            _, datos = await chat.completar_chat(
                sesion["agente"],
                [{"role": "system", "content": instrucciones}, *sesion["mensajes"]],
                False, herramientas=HERRAMIENTAS + (HERRAMIENTAS_ESCRITURA if escritura else []),
                skills_solicitadas=sesion["skills"],
                workspace_id=sesion["workspace_id"], registrar_herramienta=registrar,
                modo=sesion.get("modo"),
            )
            try:
                if not isinstance(datos.get("choices"), list) or len(datos["choices"]) != 1:
                    raise ValueError
                eleccion = datos["choices"][0]
                mensaje = eleccion["message"]
                motivo = eleccion["finish_reason"]
                if not isinstance(mensaje, dict):
                    raise ValueError
            except (KeyError, IndexError, TypeError, ValueError) as fallo:
                raise ErrorSesion(502, "El modelo devolvió una respuesta inválida.") from fallo
            if motivo == "tool_calls":
                llamadas = mensaje.get("tool_calls")
                if not isinstance(llamadas, list) or len(llamadas) != 1:
                    raise ErrorSesion(502, "La sesión requiere una sola llamada de interacción por vez.")
                llamada_id, nombre = _identidad_llamada(llamadas[0])
                admitidas = {"preguntar_usuario", "actualizar_plan"}
                if escritura:
                    admitidas.update(("archivos_crear", "archivos_editar"))
                if nombre not in admitidas:
                    raise ErrorSesion(502, "El modelo devolvió una herramienta no admitida en la sesión.")
                try:
                    argumentos = json.loads(llamadas[0]["function"]["arguments"])
                    if not isinstance(argumentos, dict):
                        raise ValueError
                except (KeyError, TypeError, ValueError):
                    await informar_error(
                        mensaje, llamada_id, nombre, "Argumentos inválidos: envía un objeto JSON válido.",
                    )
                    continue
                if nombre in ("archivos_crear", "archivos_editar") and escritura:
                    try:
                        propuesta = await asyncio.to_thread(
                            edicion_archivos.preparar, sesion["workspace_id"], nombre, argumentos,
                        )
                    except edicion_archivos.ErrorEdicion as fallo:
                        logger.warning("Propuesta de archivo inválida en sesión %s: %s", identificador, fallo)
                        sesion["mensajes"].extend([mensaje, {
                            "role": "tool", "tool_call_id": llamada_id,
                            "content": f"No se pudo preparar el cambio: {fallo}",
                        }])
                        await ejecutar("guardar", sesion, "ejecutando")
                        continue
                    propuesta["llamada_id"] = llamada_id
                    sesion["mensajes"].append(mensaje)
                    sesion["aprobacion"] = propuesta
                    await ejecutar("guardar", sesion, "aprobacion")
                    finalizada = True
                    return await ejecutar("obtener", identificador)
                if nombre == "preguntar_usuario":
                    pregunta = argumentos.get("pregunta")
                    if not isinstance(pregunta, str) or not pregunta.strip() or len(pregunta) > 4000:
                        await informar_error(
                            mensaje, llamada_id, nombre,
                            "Pregunta inválida: pregunta debe ser texto no vacío de hasta 4000 caracteres.",
                        )
                        continue
                    sesion["mensajes"].append(mensaje)
                    sesion["pregunta"] = {"id": llamada_id, "texto": pregunta}
                    await ejecutar("guardar", sesion, "esperando")
                    finalizada = True
                    return await ejecutar("obtener", identificador)
                pasos = argumentos.get("pasos")
                if not isinstance(pasos, list) or len(pasos) > 20 or any(
                    not isinstance(paso, dict)
                    or not isinstance(paso.get("descripcion"), str)
                    or not paso["descripcion"].strip()
                    or len(paso["descripcion"]) > 500
                    or paso.get("estado") not in ("pendiente", "en_curso", "completado")
                    for paso in pasos
                ):
                    await informar_error(
                        mensaje, llamada_id, nombre,
                        "Plan inválido: pasos debe contener hasta 20 objetos con descripcion no vacía "
                        "de hasta 500 caracteres y estado pendiente, en_curso o completado.",
                    )
                    continue
                sesion["plan"] = pasos
                sesion["mensajes"].extend([mensaje, {
                    "role": "tool", "tool_call_id": llamada_id, "content": "Plan actualizado.",
                }])
                await ejecutar("guardar", sesion, "ejecutando")
                continue
            contenido = mensaje.get("content")
            if motivo != "stop" or not isinstance(contenido, str) or not contenido.strip():
                raise ErrorSesion(502, "La respuesta del modelo está incompleta o vacía.")
            sesion["mensajes"].append({"role": "assistant", "content": contenido})
            await ejecutar("guardar", sesion, "lista")
            finalizada = True
            return await ejecutar("obtener", identificador)
        raise ErrorSesion(502, "Se alcanzó el límite de pasos de la sesión.")
    finally:
        if not finalizada:
            await asyncio.shield(ejecutar("guardar", sesion, "interrumpida"))
