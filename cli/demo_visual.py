"""Muestra los elementos del chat sin conectarse a un servidor."""

import argparse
import os
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from rich.text import Text
import httpx
from prompt_toolkit import PromptSession
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.styles import Style

from cli import aplicacion
from cli import tema
from cli.entrada import _enmarcar_sesion, _modo_simple, _preparar_salida, _recuadro_simulado, _teclas_entrada


def mostrar_entrada(cli, simple):
    if "NO_COLOR" in os.environ or not aplicacion._es_terminal():
        aplicacion.console.print("Entrada simulada: > Escribe tu mensaje aquí...")
    elif simple:
        aplicacion.console.print(_recuadro_simulado(True, aplicacion.console.width, demo=True))
    else:
        with create_pipe_input() as entrada:
            sesion = PromptSession(
                input=entrada, multiline=True, placeholder="Escribe un mensaje o / para comandos",
                style=Style.from_dict(tema.PT_ESTILOS), key_bindings=_teclas_entrada(),
            )
            _enmarcar_sesion(sesion, lambda: cli.agente)
            entrada.send_text("\r")
            sesion.prompt("> ", bottom_toolbar=cli._barra_estado)
    aplicacion.console.print(Text(cli._barra_estado(), style=tema.ATENUADO))


def mostrar_demo(simple=False):
    _preparar_salida()
    simple = _modo_simple(simple)
    aplicacion.console.simple = simple
    aplicacion.console.no_color = simple or "NO_COLOR" in os.environ
    from types import SimpleNamespace
    cli = aplicacion.ChatCLI(SimpleNamespace(base_url="http://localhost:8000"), simple=simple)
    cli.agente = "Asistente"
    cli.datos_agente = {"skills": ["web"]}
    cli.workspace_id = "proyecto"
    cli.sesion_id = "ejemplo"
    cli.ultimo_uso = {"total_tokens": 128}

    cli._mostrar_inicio()
    cli.agentes = [{"id": "Asistente"}, {"id": "Otro agente"}]
    cli._mostrar_tabla_agentes()
    aplicacion.mostrar_usuario(aplicacion.console, "¿Cómo organizo una tarea pequeña?")
    aplicacion._encabezado(cli.agente, tema.ASISTENTE)
    salida = aplicacion.SalidaMarkdown()
    salida.agregar(
        "Una forma sencilla es dividir el trabajo:\n\n"
        "1. **Preparar** el entorno.\n2. Implementar el cambio.\n3. Verificar el resultado.\n\n"
        "```python\nprint('Hola, mundo')\n```\n\n"
        "| Etapa | Estado |\n| --- | --- |\n| Preparación | Lista |\n"
        "\n> Comprueba el resultado antes de continuar.\n"
    )
    salida.cerrar()
    aplicacion.mostrar_pie(aplicacion.console, 1.2, 128)
    aplicacion._encabezado("Respuesta larga", tema.ASISTENTE)
    larga = aplicacion.SalidaMarkdown()
    larga.agregar("\n\n".join(f"Párrafo {n}: una explicación de ejemplo." for n in range(1, 21)))
    larga.cerrar()
    aplicacion._error_ui("Ejemplo de error.")
    redireccion = httpx.Response(302, headers={"Location": "https://localhost:8000"})
    aplicacion._error_ui(aplicacion.ClienteAPI._detalle_error(redireccion))
    aplicacion._aviso("Ejemplo de aviso.")
    aplicacion._informacion("Ejemplo de información.")
    aplicacion._exito("Ejemplo de confirmación.")
    cli._mostrar_sesion({
        "estado": "aprobacion", "plan": [], "mensajes": [],
        "aprobacion": {
            "id": "demo", "ruta": "ejemplo.txt", "operacion": "editar",
            "diff": "--- anterior\n+++ nuevo\n@@ -1 +1 @@\n-hola\n+hola, mundo\n",
        },
    })
    mostrar_entrada(cli, simple)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Demo visual del chat sin servidor.")
    parser.add_argument("--simple", action="store_true", help="Usa bordes ASCII.")
    mostrar_demo(parser.parse_args().simple)
