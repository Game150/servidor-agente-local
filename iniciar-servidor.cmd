@echo off
setlocal

pushd "%~dp0"
if errorlevel 1 (
    echo Error: no se pudo acceder al directorio del proyecto.
    exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
    echo Error: no se encontro .venv\Scripts\python.exe.
    echo Crea el entorno virtual e instala las dependencias indicadas en README.md.
    popd
    exit /b 1
)

echo Iniciando API en http://127.0.0.1:8000. Presiona Ctrl+C para detenerla.
".venv\Scripts\python.exe" -m granian --interface asgi --workers 1 --host 127.0.0.1 --port 8000 app.main:app
set "resultado=%errorlevel%"
if not "%resultado%"=="0" echo Error: el servidor termino con codigo %resultado%.
popd
exit /b %resultado%
