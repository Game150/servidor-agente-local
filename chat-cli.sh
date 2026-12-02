#!/bin/sh

cd -- "$(dirname -- "$0")" || {
    echo "Error: no se pudo acceder al directorio del proyecto." >&2
    exit 1
}

if [ ! -x ".venv-linux/bin/python" ]; then
    echo "Error: no se encontro .venv-linux/bin/python ejecutable." >&2
    echo "Crea el entorno virtual Linux e instala las dependencias del proyecto." >&2
    exit 1
fi

if [ -z "${API_KEY:-}" ] && [ -f ".env" ]; then
    set -a
    . ./.env || {
        set +a
        echo "Error: no se pudo cargar el archivo .env." >&2
        exit 1
    }
    set +a
fi

export SERVIDOR_URL="${SERVIDOR_URL:-http://192.168.10.254:8000}"
exec .venv-linux/bin/python chat_cli.py "$@"
