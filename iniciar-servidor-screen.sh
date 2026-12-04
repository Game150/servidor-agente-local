#!/bin/sh

cd -- "$(dirname -- "$0")" || {
    echo "Error: no se pudo acceder al directorio del proyecto." >&2
    exit 1
}

if ! command -v screen >/dev/null 2>&1; then
    echo "Error: screen no esta instalado. En Debian o Ubuntu: sudo apt install screen" >&2
    exit 1
fi

screen -q -ls servidor-agente-local
estado=$?
case "$estado" in
    9) ;;
    1[0-9]|[2-9][0-9]|[1-9][0-9][0-9])
        echo "Error: ya existe una sesion screen coincidente; revisa screen -ls." >&2
        exit 1
        ;;
    *)
        echo "Error: no se pudo comprobar las sesiones screen (codigo $estado)." >&2
        exit 1
        ;;
esac

if [ ! -f "./iniciar-servidor.sh" ]; then
    echo "Error: no se encontro iniciar-servidor.sh." >&2
    exit 1
fi

screen -dmS servidor-agente-local sh -c '
    sh ./iniciar-servidor.sh
    estado=$?
    if [ "$estado" -ne 0 ]; then
        printf "\nEl servidor termino con error (%s). Presiona Enter para cerrar la sesion.\n" "$estado"
        read -r respuesta
    fi
    exit "$estado"
' || {
    echo "Error: no se pudo iniciar screen." >&2
    exit 1
}

intentos=0
until screen -S servidor-agente-local -Q windows >/dev/null 2>&1; do
    intentos=$((intentos + 1))
    if [ "$intentos" -ge 3 ]; then
        echo "Error: la sesion screen no esta disponible; revisa screen -ls." >&2
        exit 1
    fi
    sleep 1
done

echo "Sesion screen creada. Comprueba el arranque con: screen -r servidor-agente-local"
echo "Para separarte sin detener el servidor: Ctrl+A, luego D."
