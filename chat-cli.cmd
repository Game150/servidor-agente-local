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

".venv\Scripts\python.exe" "%~dp0chat_cli.py" %*
set "resultado=%errorlevel%"
popd
exit /b %resultado%
