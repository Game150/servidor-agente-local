"""Mide la búsqueda híbrida con índices temporales; no modifica índices reales.

Ejecutar con Python 3.13 desde la raíz del proyecto. Si el p95 supera 200 ms,
se necesita NumPy en el entorno de ejecución para comparar el prototipo.
--salida guarda resultados parciales por tamaño; cada repetición muestra progreso.
La carga medida incluye lectura de filas SQLite y deserialización de sus vectores.
"""

import argparse
import ctypes
import hashlib
import json
import math
import random
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import time
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from app.nucleo.config import CODE_SEARCH_WORKSPACE, EMBEDDINGS_MODEL, LOG_DIR
from app.servicios.indice_codigo import IndiceCodigo, MAX_RESULTADOS, RRF_K

CONSULTA = "sqlite consulta indice"
TAMANOS = (1000, 10000, 50000)


def estadisticas(valores):
    ordenados = sorted(valores)
    return {
        "mediana_ms": statistics.median(ordenados) * 1000,
        "p95_ms": ordenados[math.ceil(0.95 * len(ordenados)) - 1] * 1000,
    }


def memoria_pico_mib():
    if sys.platform != "win32":
        raise RuntimeError("La medición de memoria pico requiere Windows.")

    class Contadores(ctypes.Structure):
        _fields_ = [
            ("cb", ctypes.c_ulong),
            ("PageFaultCount", ctypes.c_ulong),
            ("PeakWorkingSetSize", ctypes.c_size_t),
            ("WorkingSetSize", ctypes.c_size_t),
            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
            ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
            ("PagefileUsage", ctypes.c_size_t),
            ("PeakPagefileUsage", ctypes.c_size_t),
        ]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    psapi = ctypes.WinDLL("psapi", use_last_error=True)
    kernel32.GetCurrentProcess.restype = ctypes.c_void_p
    psapi.GetProcessMemoryInfo.argtypes = [
        ctypes.c_void_p, ctypes.POINTER(Contadores), ctypes.c_ulong
    ]
    psapi.GetProcessMemoryInfo.restype = ctypes.c_int
    contadores = Contadores()
    contadores.cb = ctypes.sizeof(contadores)
    if not psapi.GetProcessMemoryInfo(
        kernel32.GetCurrentProcess(), ctypes.byref(contadores), contadores.cb
    ):
        raise ctypes.WinError(ctypes.get_last_error())
    return round(contadores.PeakWorkingSetSize / 1024**2, 1)


def indice_real():
    if not CODE_SEARCH_WORKSPACE or not CODE_SEARCH_WORKSPACE.is_dir():
        return None
    identificador = hashlib.sha256(
        str(CODE_SEARCH_WORKSPACE.resolve()).encode("utf-8")
    ).hexdigest()
    ruta = LOG_DIR / "indices" / f"codigo-{identificador}.sqlite3"
    if not ruta.is_file():
        return None
    # SQLite no acepta autoridades UNC en URI; usar la unidad mapeada equivalente.
    logs_mapeados = Path.cwd() / "logs"
    if logs_mapeados.is_dir() and logs_mapeados.samefile(LOG_DIR):
        ruta = logs_mapeados / "indices" / ruta.name
    if ruta.drive.startswith("\\"):
        raise RuntimeError("El índice real necesita una unidad mapeada para abrirlo en solo lectura.")
    return ruta


def leer_info(ruta):
    with closing(sqlite3.connect(ruta.absolute().as_uri() + "?mode=ro", uri=True)) as conexion:
        cantidad = conexion.execute("SELECT COUNT(*) FROM fragmentos").fetchone()[0]
        fila = conexion.execute("SELECT vector FROM fragmentos LIMIT 1").fetchone()
        if not fila:
            raise RuntimeError("El índice real no contiene vectores.")
        dimension = len(json.loads(fila[0]))
        metadata = dict(conexion.execute("SELECT clave, valor FROM metadata"))
        if metadata.get("modelo") != EMBEDDINGS_MODEL:
            raise RuntimeError("El índice real no corresponde al modelo de embeddings configurado.")
        return cantidad, dimension


def copiar_indice(origen, destino):
    with closing(sqlite3.connect(origen.absolute().as_uri() + "?mode=ro", uri=True)) as fuente:
        with closing(sqlite3.connect(destino)) as copia:
            fuente.backup(copia)


def vector_normalizado(rng, dimension):
    valores = [rng.uniform(-1, 1) for _ in range(dimension)]
    norma = math.sqrt(sum(x * x for x in valores))
    return [x / norma for x in valores]


def crear_sintetico(ruta, cantidad, dimension, proyecto):
    indice = IndiceCodigo(proyecto, ruta.parent, "http://127.0.0.1", "benchmark", "")
    indice.ruta = ruta
    rng = random.Random(20261127)
    bases = [vector_normalizado(rng, dimension) for _ in range(256)]
    relleno = "def funcion(valor): return valor + 1\n" * 27

    def filas():
        for i in range(cantidad):
            vector = bases[i % len(bases)].copy()
            vector[0] += (i // len(bases)) * 0.000001
            norma = math.sqrt(sum(x * x for x in vector))
            vector = [x / norma for x in vector]
            texto = ("sqlite consulta indice\n" if i % 100 == 0 else "") + relleno
            yield (f"archivo_{i:06}.py", 1, 28, texto, json.dumps(vector))

    with closing(indice._conexion()) as conexion, conexion:
        conexion.execute("INSERT INTO metadata VALUES ('modelo', 'benchmark')")
        conexion.executemany("INSERT INTO fragmentos VALUES (?, ?, ?, ?, ?)", filas())


def consultas(dimension, repeticiones):
    rng = random.Random(42)
    return [vector_normalizado(rng, dimension) for _ in range(repeticiones)]


class ConexionMedida:
    def __init__(self, conexion, medicion):
        self.conexion = conexion
        self.medicion = medicion

    def execute(self, sql, *args):
        cursor = self.conexion.execute(sql, *args)
        if not sql.startswith("SELECT rowid, ruta, inicio, fin, texto, vector FROM fragmentos"):
            return cursor

        def filas():
            iterador = iter(cursor)
            while True:
                inicio = time.perf_counter()
                try:
                    fila = next(iterador)
                except StopIteration:
                    return
                self.medicion["carga"] += time.perf_counter() - inicio
                yield fila

        return filas()

    def __getattr__(self, nombre):
        return getattr(self.conexion, nombre)


def medir_actual(ruta, proyecto, dimension, repeticiones):
    with closing(sqlite3.connect(ruta)) as conexion:
        metadata = dict(conexion.execute("SELECT clave, valor FROM metadata"))
    indice = IndiceCodigo(
        proyecto, ruta.parent, "http://127.0.0.1", metadata["modelo"], "",
        metadata.get("prefijo_documento", ""), metadata.get("prefijo_consulta", ""),
    )
    indice.ruta = ruta
    latencias, cargas, rankings = [], [], []
    conexion_original = indice._conexion
    loads_original = json.loads
    for numero, vector in enumerate(consultas(dimension, repeticiones), 1):
        medicion = {"carga": 0.0, "vectores": 0}

        def cargar_vector(texto):
            inicio = time.perf_counter()
            resultado = loads_original(texto)
            medicion["carga"] += time.perf_counter() - inicio
            medicion["vectores"] += 1
            return resultado

        def conexion_medida():
            return ConexionMedida(conexion_original(), medicion)

        with (
            patch.object(indice, "_embedding", return_value=vector),
            patch.object(indice, "_conexion", side_effect=conexion_medida),
            patch.object(json, "loads", new=cargar_vector),
        ):
            inicio = time.perf_counter()
            resultado = indice.buscar(CONSULTA, limite=MAX_RESULTADOS)
            latencias.append(time.perf_counter() - inicio)
        rankings.append([(x["ruta"], x["linea_inicio"], x["linea_fin"]) for x in resultado])
        cargas.append(medicion["carga"])
        print(
            f"  actual {numero}/{repeticiones}: {latencias[-1] * 1000:.0f} ms "
            f"({medicion['vectores']} vectores)", file=sys.stderr, flush=True,
        )
    return {
        "latencia": estadisticas(latencias),
        "carga_deserializacion": estadisticas(cargas),
        "memoria_pico_mib": memoria_pico_mib(),
        "rankings": rankings,
    }


def medir_numpy(ruta, dimension, repeticiones):
    import numpy as np

    inicio = time.perf_counter()
    with closing(sqlite3.connect(ruta)) as conexion:
        cantidad = conexion.execute("SELECT COUNT(*) FROM fragmentos").fetchone()[0]
        matriz = np.empty((cantidad, dimension), dtype=np.float32)
        ids = np.empty(cantidad, dtype=np.int64)
        detalles = {}
        for i, (rowid, nombre, linea, fin, texto, vector) in enumerate(conexion.execute(
            "SELECT rowid, ruta, inicio, fin, texto, vector FROM fragmentos ORDER BY rowid"
        )):
            ids[i] = rowid
            matriz[i] = json.loads(vector)
            detalles[rowid] = (nombre, linea, fin)
        normas = np.linalg.norm(matriz, axis=1)
        if np.any(normas == 0) or not np.all(np.isfinite(normas)):
            raise ValueError("El índice contiene vectores sin norma válida.")
        matriz /= normas[:, None]
        indices = {int(rowid): i for i, rowid in enumerate(ids)}
        carga = time.perf_counter() - inicio

        latencias, rankings = [], []
        for numero, vector in enumerate(consultas(dimension, repeticiones), 1):
            inicio = time.perf_counter()
            consulta = np.asarray(vector, dtype=np.float32)
            consulta /= np.linalg.norm(consulta)
            puntajes = matriz @ consulta
            posiciones = np.lexsort((ids, -puntajes))[:MAX_RESULTADOS]
            semanticos = [int(ids[posicion]) for posicion in posiciones]
            textuales = [
                fila[0] for fila in conexion.execute(
                    "SELECT rowid FROM fragmentos_fts WHERE fragmentos_fts MATCH ? "
                    "ORDER BY bm25(fragmentos_fts), rowid LIMIT ?",
                    (IndiceCodigo._consulta_fts(CONSULTA), MAX_RESULTADOS),
                )
            ]
            puestos = {}
            for rango, rowid in enumerate(semanticos, 1):
                puestos[rowid] = puestos.get(rowid, 0.0) + 1 / (RRF_K + rango)
            for rango, rowid in enumerate(textuales, 1):
                puestos[rowid] = puestos.get(rowid, 0.0) + 1 / (RRF_K + rango)
            orden = sorted(
                puestos,
                key=lambda rowid: (
                    -puestos[rowid], -round(float(puntajes[indices[rowid]]), 4),
                    detalles[rowid][0], detalles[rowid][1],
                ),
            )
            rankings.append([detalles[rowid] for rowid in orden[:MAX_RESULTADOS]])
            latencias.append(time.perf_counter() - inicio)
            print(
                f"  numpy {numero}/{repeticiones}: {latencias[-1] * 1000:.0f} ms",
                file=sys.stderr, flush=True,
            )
    return {
        "latencia": estadisticas(latencias),
        "carga_inicial_ms": round(carga * 1000, 2),
        "memoria_pico_mib": memoria_pico_mib(),
        "rankings": rankings,
    }


def ejecutar_worker(modo, ruta, proyecto, dimension, repeticiones):
    comando = [
        sys.executable, str(Path(__file__).absolute()), "--worker", modo,
        "--ruta", str(ruta), "--proyecto", str(proyecto),
        "--dimension", str(dimension), "--repeticiones", str(repeticiones),
    ]
    resultado = subprocess.run(comando, stdout=subprocess.PIPE, text=True)
    if resultado.returncode:
        raise RuntimeError(f"El proceso de benchmark terminó con código {resultado.returncode}.")
    return json.loads(resultado.stdout)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repeticiones", type=int, default=20)
    parser.add_argument("--dimension", type=int)
    parser.add_argument("--reutilizar", type=Path, help="Directorio de índices sintéticos ya generados")
    parser.add_argument("--salida", type=Path, help="Guardar resultados parciales en JSON")
    parser.add_argument("--worker", choices=("actual", "numpy"))
    parser.add_argument("--ruta", type=Path)
    parser.add_argument("--proyecto", type=Path)
    args = parser.parse_args()
    if args.repeticiones < 20:
        parser.error("Se requieren al menos 20 repeticiones.")
    if args.worker:
        if not args.ruta or not args.proyecto or not args.dimension:
            parser.error("El proceso auxiliar requiere ruta, proyecto y dimensión.")
        if args.worker == "actual":
            resultado = medir_actual(args.ruta, args.proyecto, args.dimension, args.repeticiones)
        else:
            resultado = medir_numpy(args.ruta, args.dimension, args.repeticiones)
        print(json.dumps(resultado))
        return

    real = indice_real()
    if real:
        cantidad_real, dimension = leer_info(real)
        if args.dimension and args.dimension != dimension:
            parser.error("La dimensión solicitada no coincide con el índice real.")
    elif args.dimension:
        cantidad_real, dimension = None, args.dimension
    else:
        parser.error("No hay índice real consultable; indique --dimension.")

    resultados = []

    def guardar(finalizado):
        resumen = {
            "dimension": dimension,
            "repeticiones": args.repeticiones,
            "embeddings": "simulados; no incluye inferencia ni red",
            "finalizado": finalizado,
            "resultados": resultados,
        }
        contenido = json.dumps(resumen, ensure_ascii=False, indent=2)
        if args.salida:
            args.salida.write_text(contenido + "\n", encoding="utf-8")
        return contenido

    with tempfile.TemporaryDirectory(prefix="bench-busqueda-") as temporal:
        raiz = args.reutilizar if args.reutilizar else Path(temporal)
        proyecto = raiz / "proyecto"
        proyecto.mkdir(exist_ok=True)
        muestras = []
        if real:
            copia = raiz / "real.sqlite3"
            if args.reutilizar:
                if leer_info(copia) != (cantidad_real, dimension):
                    raise ValueError("La copia reutilizada no coincide con el índice real.")
            else:
                copiar_indice(real, copia)
            muestras.append(("real", cantidad_real, copia))
        for cantidad in TAMANOS:
            ruta = raiz / f"sintetico-{cantidad}.sqlite3"
            if args.reutilizar:
                with closing(sqlite3.connect(ruta.absolute().as_uri() + "?mode=ro", uri=True)) as conexion:
                    total = conexion.execute("SELECT COUNT(*) FROM fragmentos").fetchone()[0]
                    fila = conexion.execute("SELECT vector FROM fragmentos LIMIT 1").fetchone()
                    if total != cantidad or not fila or len(json.loads(fila[0])) != dimension:
                        raise ValueError(f"El índice sintético reutilizado no coincide: {ruta}")
            else:
                print(f"Generando {cantidad} fragmentos...", file=sys.stderr, flush=True)
                crear_sintetico(ruta, cantidad, dimension, proyecto)
            muestras.append(("sintetico", cantidad, ruta))

        comparar_numpy = None
        for tipo, cantidad, ruta in muestras:
            print(f"Midiendo {tipo}: {cantidad} fragmentos...", file=sys.stderr, flush=True)
            actual = ejecutar_worker("actual", ruta, proyecto, dimension, args.repeticiones)
            if comparar_numpy is None:
                comparar_numpy = actual["latencia"]["p95_ms"] > 200
            resultado = {"tipo": tipo, "fragmentos": cantidad, "actual": actual}
            if comparar_numpy:
                print(f"Midiendo NumPy: {cantidad} fragmentos...", file=sys.stderr, flush=True)
                numpy = ejecutar_worker(
                    "numpy", ruta, proyecto, dimension, args.repeticiones
                )
                numpy["rankings_identicos"] = numpy["rankings"] == actual["rankings"]
                numpy["consultas_con_mismo_ranking"] = sum(
                    a == b for a, b in zip(actual["rankings"], numpy["rankings"])
                )
                numpy.pop("rankings")
                resultado["numpy"] = numpy
            actual.pop("rankings")
            resultados.append(resultado)
            guardar(False)
        print(guardar(True))


if __name__ == "__main__":
    main()
