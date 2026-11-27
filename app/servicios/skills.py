import logging
import re
import unicodedata

import yaml

from app.nucleo.config import SKILLS_DIR
from app.servicios.herramientas_chat import HERRAMIENTAS

MAX_SKILLS = 50
MAX_BYTES_SKILL = 32_000
NOMBRE_SKILL = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
GRUPOS = ("desarrollo", "trabajo")
HERRAMIENTAS_CONOCIDAS = frozenset(
    ("buscar_en_web", "buscar_codigo", "indexar_proyecto", "leer_lineas")
)
logger = logging.getLogger("uvicorn.error")
_firma_cache = None
_catalogo_cache = None


def _normalizar(texto: str) -> str:
    sin_acentos = unicodedata.normalize("NFD", texto.lower())
    return "".join(c for c in sin_acentos if unicodedata.category(c) != "Mn").strip()


def _leer(ruta) -> str:
    if not ruta.resolve().is_relative_to(SKILLS_DIR.resolve()):
        raise ValueError("El archivo está fuera del directorio de skills.")
    with ruta.open("rb") as archivo:
        contenido = archivo.read(MAX_BYTES_SKILL + 1)
    if len(contenido) > MAX_BYTES_SKILL:
        raise ValueError("El archivo supera el límite de tamaño.")
    return contenido.decode("utf-8")


def _lista_textos(valor, campo: str) -> list[str]:
    if not isinstance(valor, list) or any(
        not isinstance(item, str) or not item.strip() for item in valor
    ):
        raise ValueError(f"{campo} debe ser una lista de textos no vacíos.")
    return [item.strip() for item in valor]


def _cargar_skill(ruta) -> dict:
    partes = _leer(ruta).splitlines()
    if not partes or partes[0].strip() != "---":
        raise ValueError("Falta el frontmatter YAML.")
    fin = next((i for i in range(1, len(partes)) if partes[i].strip() == "---"), None)
    if fin is None:
        raise ValueError("El frontmatter YAML no está cerrado.")
    meta = yaml.safe_load("\n".join(partes[1:fin]))
    campos = {"name", "description", "triggers", "prioridad", "modo", "herramientas", "requiere"}
    if not isinstance(meta, dict) or not campos.issubset(meta) or set(meta) - campos - {"herramientas_chat"}:
        raise ValueError("El frontmatter debe contener exactamente los campos requeridos.")
    nombre = meta["name"]
    if not isinstance(nombre, str) or len(nombre) > 64 or not NOMBRE_SKILL.fullmatch(nombre) or nombre != ruta.parent.name:
        raise ValueError("El nombre es inválido o no coincide con la carpeta.")
    descripcion = meta["description"]
    if not isinstance(descripcion, str) or not descripcion.strip() or "\n" in descripcion:
        raise ValueError("La descripción debe ser una línea no vacía.")
    instrucciones = "\n".join(partes[fin + 1:]).strip()
    if not instrucciones:
        raise ValueError("La skill no contiene instrucciones.")
    triggers = [_normalizar(t) for t in _lista_textos(meta["triggers"], "triggers")]
    if not triggers or len(set(triggers)) != len(triggers):
        raise ValueError("Los triggers deben ser no vacíos y distintos.")
    if type(meta["prioridad"]) is not int:
        raise ValueError("prioridad debe ser un entero.")
    if meta["modo"] not in ("lectura", "escritura"):
        raise ValueError("modo debe ser lectura o escritura.")
    herramientas = _lista_textos(meta["herramientas"], "herramientas")
    requiere = _lista_textos(meta["requiere"], "requiere")
    herramientas_chat = _lista_textos(meta.get("herramientas_chat", []), "herramientas_chat")
    if set(herramientas_chat) - set(HERRAMIENTAS):
        raise ValueError("Herramientas de chat inexistentes: " + ", ".join(sorted(set(herramientas_chat) - set(HERRAMIENTAS))))
    if meta["modo"] == "lectura" and "editar_archivo" in herramientas_chat:
        raise ValueError("Una skill de lectura no puede permitir editar_archivo.")
    desconocidas = (set(herramientas) | set(requiere)) - HERRAMIENTAS_CONOCIDAS
    if desconocidas:
        raise ValueError("Herramientas inexistentes: " + ", ".join(sorted(desconocidas)))
    if not set(requiere).issubset(herramientas):
        raise ValueError("Las herramientas requeridas deben estar en la lista blanca.")
    return {
        "description": descripcion.strip(), "content": instrucciones,
        "triggers": triggers, "prioridad": meta["prioridad"], "modo": meta["modo"],
        "herramientas": herramientas, "requiere": requiere, "herramientas_chat": herramientas_chat,
    }


def listar_skills() -> dict:
    global _firma_cache, _catalogo_cache
    rutas = []
    for grupo in GRUPOS:
        carpeta = SKILLS_DIR / grupo
        if carpeta.is_dir():
            base = carpeta / "_base.md"
            if base.exists():
                rutas.append(base)
            rutas.extend(sorted(carpeta.glob("*/SKILL.md")))
    firma = (str(SKILLS_DIR.resolve()), tuple(
        (str(ruta), ruta.stat().st_mtime_ns, ruta.stat().st_size, ruta.stat().st_ctime_ns)
        for ruta in rutas
    ))
    if firma == _firma_cache and _catalogo_cache is not None:
        return _catalogo_cache

    catalogo = {grupo: {"base": "", "skills": {}} for grupo in GRUPOS}
    for grupo in GRUPOS:
        base = SKILLS_DIR / grupo / "_base.md"
        try:
            catalogo[grupo]["base"] = _leer(base).strip()
            if not catalogo[grupo]["base"]:
                raise ValueError("La base está vacía.")
        except (OSError, UnicodeError, ValueError) as error:
            logger.warning("Base de skills inválida '%s': %s", grupo, error)
            continue
        vistos = {}
        archivos = sorted((SKILLS_DIR / grupo).glob("*/SKILL.md"))
        if len(archivos) > MAX_SKILLS:
            logger.warning("El grupo %s supera el límite de %d skills.", grupo, MAX_SKILLS)
            archivos = archivos[:MAX_SKILLS]
        for ruta in archivos:
            try:
                skill = _cargar_skill(ruta)
            except (OSError, UnicodeError, yaml.YAMLError, ValueError) as error:
                logger.warning("Skill inválida '%s': %s", ruta, error)
                continue
            for trigger in skill["triggers"]:
                if trigger in vistos:
                    logger.warning("Trigger duplicado '%s' en %s y %s.", trigger, vistos[trigger], ruta.parent.name)
                else:
                    vistos[trigger] = ruta.parent.name
            catalogo[grupo]["skills"][ruta.parent.name] = skill
    _firma_cache, _catalogo_cache = firma, catalogo
    return catalogo


def elegir_skills(texto: str, skills: dict, disponibles: set[str]) -> list[tuple[str, int]]:
    texto = _normalizar(texto)
    puntajes = []
    for nombre, skill in skills.items():
        if not set(skill["requiere"]).issubset(disponibles):
            continue
        puntaje = sum(bool(re.search(r"\b" + re.escape(t), texto)) for t in skill["triggers"])
        if puntaje:
            puntajes.append((nombre, puntaje))
    puntajes.sort(key=lambda item: (-item[1], -skills[item[0]]["prioridad"], item[0]))
    return puntajes[:2]
