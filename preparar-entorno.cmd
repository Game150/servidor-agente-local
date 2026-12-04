@echo off
setlocal

pushd "%~dp0"
if errorlevel 1 (
    echo Error: no se pudo acceder al directorio del proyecto.
    exit /b 1
)

if exist ".venv\Scripts\python.exe" goto instalar
if exist ".venv" (
    echo Error: .venv existe pero no contiene Scripts\python.exe.
    echo Revisa o renombra ese directorio antes de volver a intentarlo.
    popd
    exit /b 1
)

where py >nul 2>nul
if errorlevel 1 goto probar_python
py -3 -c "import sys; sys.exit(sys.version_info < (3, 10))" >nul 2>nul
if errorlevel 1 goto probar_python
echo Creando entorno virtual .venv...
py -3 -m venv .venv
if errorlevel 1 goto error_creacion
goto instalar

:probar_python
python -c "import sys; sys.exit(sys.version_info < (3, 10))" >nul 2>nul
if errorlevel 1 (
    echo Error: instala Python 3.10 o posterior y habilitalo en PATH.
    popd
    exit /b 1
)
echo Creando entorno virtual .venv...
python -m venv .venv
if errorlevel 1 goto error_creacion
goto instalar

:error_creacion
echo Error: no se pudo crear el entorno virtual.
popd
exit /b 1

:instalar
".venv\Scripts\python.exe" -c "import sys; sys.exit(sys.version_info < (3, 10))"
if errorlevel 1 (
    echo Error: el Python del entorno no funciona o es anterior a 3.10.
    popd
    exit /b 1
)
echo Instalando o actualizando dependencias de requirements.txt...
".venv\Scripts\python.exe" -m pip install --upgrade -r requirements.txt
if errorlevel 1 (
    echo Error: no se pudieron instalar las dependencias.
    popd
    exit /b 1
)
".venv\Scripts\python.exe" -m pip check
if errorlevel 1 (
    echo Error: hay dependencias incompatibles en el entorno.
    popd
    exit /b 1
)
echo Entorno listo.
popd
exit /b 0
