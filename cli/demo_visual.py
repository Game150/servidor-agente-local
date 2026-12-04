"""Muestra los elementos del chat sin conectarse a un servidor."""

import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from rich import box
from rich.panel import Panel
from rich.text import Text

from cli import aplicacion


def mostrar_demo():
    cli = aplicacion.ChatCLI(None)
    cli.agente = "Asistente"
    cli.datos_agente = {"skills": ["web"]}
    cli.workspace_id = "proyecto"
    cli.sesion_id = "ejemplo"
    cli.ultimo_uso = {"total_tokens": 128}

    aplicacion._encabezado("Tú", "bold green")
    aplicacion.console.print(Text("¿Cómo organizo una tarea pequeña?"))
    aplicacion._encabezado(cli.agente, "bold cyan")
    salida = aplicacion.SalidaMarkdown()
    salida.agregar(
        "Una forma sencilla es dividir el trabajo:\n\n"
        "1. **Preparar** el entorno.\n2. Implementar el cambio.\n3. Verificar el resultado.\n\n"
        "```python\nprint('Hola, mundo')\n```\n\n"
        "| Etapa | Estado |\n| --- | --- |\n| Preparación | Lista |\n"
    )
    salida.cerrar()
    aplicacion.console.print("[dim]1.2 s  ·  128 tokens[/dim]")
    aplicacion._encabezado("Respuesta larga", "bold cyan")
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
    aplicacion.console.print(Text(cli._barra_estado(), style="reverse"))
    aplicacion.console.print(Panel(
        Text("Escribe tu mensaje aquí…"), title="Entrada simulada", box=box.ROUNDED,
        width=min(aplicacion.console.width, 100),
    ))


if __name__ == "__main__":
    mostrar_demo()
