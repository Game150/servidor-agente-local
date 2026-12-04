#!/bin/sh

cd -- "$(dirname -- "$0")" || {
    echo "Error: no se pudo acceder al directorio del proyecto." >&2
    exit 1
}

if [ ! -x ".venv-linux/bin/python" ]; then
    if [ -e ".venv-linux" ]; then
        echo "Error: .venv-linux existe pero no contiene un Python ejecutable." >&2
        echo "Revisa o renombra ese directorio antes de volver a intentarlo." >&2
        exit 1
    fi
    if ! command -v python3 >/dev/null 2>&1 || ! python3 -c 'import sys; sys.exit(sys.version_info < (3, 10))'; then
        echo "Error: instala Python 3.10 o posterior y python3-venv." >&2
        exit 1
    fi
    echo "Creando entorno virtual .venv-linux..."
    if ! python3 -m venv .venv-linux; then
        echo "Error: no se pudo crear el entorno. Comprueba que python3-venv este instalado." >&2
        exit 1
    fi
else
    echo "Usando el entorno virtual .venv-linux existente."
fi

if ! .venv-linux/bin/python -c 'import sys; sys.exit(sys.version_info < (3, 10))'; then
    echo "Error: el Python del entorno no funciona o es anterior a 3.10." >&2
    exit 1
fi

echo "Instalando o actualizando dependencias de requirements.txt..."
if ! .venv-linux/bin/python -m pip install --upgrade -r requirements.txt; then
    echo "Error: no se pudieron instalar las dependencias." >&2
    exit 1
fi
if ! .venv-linux/bin/python -m pip check; then
    echo "Error: hay dependencias incompatibles en el entorno." >&2
    exit 1
fi
echo "Entorno listo."
