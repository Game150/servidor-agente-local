import json
import os

import httpx

URL = os.environ.get("SERVIDOR_URL", "http://127.0.0.1:8000").rstrip("/")
KEY = os.environ.get("API_KEY", "")
CABECERAS = {"Authorization": f"Bearer {KEY}"} if KEY else {}


def elegir_agente(cliente):
    r = cliente.get(f"{URL}/v1/models", headers=CABECERAS)
    r.raise_for_status()
    ids = [m["id"] for m in r.json()["data"]]
    for i, nombre in enumerate(ids, 1):
        print(f"{i}. {nombre}")
    while True:
        eleccion = input("Agente: ").strip()
        if eleccion.isdigit() and 1 <= int(eleccion) <= len(ids):
            return ids[int(eleccion) - 1]


def elegir_proyecto(cliente):
    r = cliente.get(f"{URL}/proyectos", headers=CABECERAS)
    r.raise_for_status()
    datos = r.json()
    nombres = datos["proyectos"]
    if not nombres:
        print("No hay proyectos configurados.")
        return None
    for i, nombre in enumerate(nombres, 1):
        marca = " (predeterminado)" if nombre == datos["predeterminado"] else ""
        print(f"{i}. {nombre}{marca}")
    while True:
        eleccion = input("Proyecto (Enter cancela): ").strip()
        if not eleccion:
            return None
        if eleccion.isdigit() and 1 <= int(eleccion) <= len(nombres):
            return nombres[int(eleccion) - 1]


def responder(cliente, agente, mensajes, proyecto=None):
    cuerpo = {"model": agente, "messages": mensajes, "stream": True}
    if proyecto is not None:
        cuerpo["proyecto"] = proyecto
    texto = ""
    pensando = False
    try:
        with cliente.stream("POST", f"{URL}/v1/chat/completions",
                            json=cuerpo, headers=CABECERAS) as r:
            if r.status_code != 200:
                r.read()
                print(f"Error {r.status_code}: {r.text[:300]}")
                return ""
            for linea in r.iter_lines():
                if not linea.startswith("data:"):
                    continue
                dato = linea[5:].strip()
                if dato == "[DONE]":
                    break
                try:
                    delta = json.loads(dato)["choices"][0]["delta"]
                except (json.JSONDecodeError, KeyError, IndexError):
                    continue
                if delta.get("reasoning_content") and not pensando:
                    print("[pensando...]", flush=True)
                    pensando = True
                parte = delta.get("content")
                if parte:
                    texto += parte
                    print(parte, end="", flush=True)
    except KeyboardInterrupt:
        print("\n[cortado]", end="")
    except httpx.HTTPError as e:
        print(f"\nError de conexión: {e}", end="")
    print()
    return texto


def main():
    # Sin límite de lectura: cargar un modelo puede tardar casi un minuto.
    with httpx.Client(timeout=httpx.Timeout(None, connect=5.0)) as cliente:
        try:
            agente = elegir_agente(cliente)
        except httpx.HTTPError as e:
            print(f"No pude conectar con {URL}: {e}")
            return
        mensajes = []
        proyecto = None
        print("Comandos: /nuevo  /agente  /proyecto  /salir")
        while True:
            try:
                entrada = input("\n> ").strip()
            except (KeyboardInterrupt, EOFError):
                break
            if not entrada:
                continue
            if entrada == "/salir":
                break
            if entrada == "/nuevo":
                mensajes = []
                print("Conversación nueva.")
                continue
            if entrada == "/agente":
                agente = elegir_agente(cliente)
                mensajes = []
                continue
            if entrada == "/proyecto":
                try:
                    elegido = elegir_proyecto(cliente)
                except httpx.HTTPError as e:
                    print(f"No pude consultar los proyectos: {e}")
                    continue
                if elegido is not None:
                    proyecto = elegido
                    mensajes = []
                    print(f"Proyecto: {proyecto}. Conversación nueva.")
                continue
            mensajes.append({"role": "user", "content": entrada})
            texto = responder(cliente, agente, mensajes, proyecto)
            if texto:
                mensajes.append({"role": "assistant", "content": texto})
            else:
                mensajes.pop()


if __name__ == "__main__":
    main()