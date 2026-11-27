@echo off
setlocal
pushd "%~dp0"
if errorlevel 1 goto ruta_no_disponible

set "PYTHON=%CD%\.venv\Scripts\python.exe"

if not exist "%PYTHON%" goto entorno_no_encontrado

echo.
echo ========================================
echo   SERVIDOR AGENTE LOCAL
echo ========================================
echo.
echo API disponible en: http://127.0.0.1:8000
echo Para detenerla, presiona Ctrl+C.
echo Los detalles tecnicos quedan en logs\.
echo.

set "SERVIDOR_URL=http://127.0.0.1:8000"
start "Chat - Servidor Agente Local" "%PYTHON%" "%CD%\chat.py" --esperar-servidor
if errorlevel 1 echo No se pudo abrir la ventana del chat.

"%PYTHON%" -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --log-config config\uvicorn-log.json
set "EXIT_CODE=%ERRORLEVEL%"

echo.
if "%EXIT_CODE%"=="0" (
  echo Servidor detenido correctamente.
) else (
  echo El servidor se detuvo con un error. Consulta logs\ y el mensaje anterior. Codigo: %EXIT_CODE%.
)
pause
popd
exit /b %EXIT_CODE%

:entorno_no_encontrado
echo No se encontro el entorno virtual del proyecto:
echo %PYTHON%
echo.
echo Crea el entorno e instala las dependencias con:
echo python -m venv .venv
echo .venv\Scripts\python.exe -m pip install -r requirements.txt
echo.
pause
popd
exit /b 1

:ruta_no_disponible
echo No se pudo acceder a la carpeta del proyecto:
echo %~dp0
echo.
pause
exit /b 1
