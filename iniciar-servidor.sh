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

case "${API_KEY:-}" in
    *[![:space:]]*) ;;
    *)
        echo "Error: define API_KEY antes de iniciar el servidor en la red." >&2
        exit 1
        ;;
esac

echo "Iniciando API en http://192.168.10.254:8000. Presiona Ctrl+C para detenerla."
exec .venv-linux/bin/python -m granian --interface asgi --workers 1 --host 192.168.10.254 --port 8000 app.main:app
