"""Muestra los elementos del chat sin conectarse a un servidor."""

import argparse
import os
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from rich.text import Text

from cli import aplicacion
from cli import tema
from cli.entrada import _modo_simple, _preparar_salida, _recuadro_simulado


def mostrar_demo(simple=False):
    _preparar_salida()
    simple = _modo_simple(simple)
    aplicacion.console.simple = simple
    cli = aplicacion.ChatCLI(None, simple=simple)
    cli.agente = "Asistente"
    cli.datos_agente = {"skills": ["web"]}
    cli.workspace_id = "proyecto"
    cli.sesion_id = "ejemplo"
    cli.ultimo_uso = {"total_tokens": 128}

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
    aplicacion._aviso("Ejemplo de aviso.")
    cli._mostrar_sesion({
        "estado": "aprobacion", "plan": [], "mensajes": [],
        "aprobacion": {
            "id": "demo", "ruta": "ejemplo.txt", "operacion": "editar",
            "diff": "--- anterior\n+++ nuevo\n@@ -1 +1 @@\n-hola\n+hola, mundo\n",
        },
    })
    aplicacion.console.print(Text(cli._barra_estado(), style=tema.ATENUADO))
    if "NO_COLOR" in os.environ or not aplicacion._es_terminal():
        aplicacion.console.print("Entrada simulada: > Escribe tu mensaje aquí...")
    else:
        aplicacion.console.print(_recuadro_simulado(simple, aplicacion.console.width, demo=True))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Demo visual del chat sin servidor.")
    parser.add_argument("--simple", action="store_true", help="Usa bordes ASCII.")
    mostrar_demo(parser.parse_args().simple)
