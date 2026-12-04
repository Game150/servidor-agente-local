"""Punto de entrada y compatibilidad del CLI interactivo."""

import sys

from cli import aplicacion

if __name__ == "__main__":
    sys.exit(aplicacion.main())

# Mantiene los parches históricos de chat_cli.console y demás nombres compartidos.
sys.modules[__name__] = aplicacion
