# Servidor Agente Local

API local para conversar con agentes configurados sobre modelos GGUF mediante
`llama-server` de llama.cpp. Expone endpoints compatibles con OpenAI para chat,
continuaciones y listado de modelos; agrega memoria local, skills declarativas,
administración MCP y operaciones del motor.

## Arquitectura

```text
Cliente OpenAI / OpenCode
          │ HTTP, JSON, SSE
          ▼
app/nucleo/       ASGI, enrutamiento, errores, respuestas y autenticación
          ▼
app/rutas/        valida solicitudes y adapta respuestas HTTP
          ▼
app/servicios/    chat, completions, agentes, motor, memoria, skills y MCP
          ▼
llama-server      proceso local administrado por la aplicación
```

- [`app/main.py`](app/main.py) ensambla la aplicación, registra las rutas y
  cierra el motor y los clientes MCP al apagar.
- `app/nucleo/` implementa el contrato ASGI sin depender de un framework web:
  procesa HTTP, aplica autenticación opcional, enruta por método y ruta, y
  serializa JSON o flujos SSE.
- `app/rutas/` valida los cuerpos, parámetros y formatos de cada endpoint.
  Las rutas delegan la lógica a `app/servicios/`.
- `app/servicios/` contiene la configuración de agentes, la coordinación del
  proceso de inferencia, los clientes HTTP, SQLite, la compactación, las skills
  y MCP.
- `config/` contiene YAML de agentes, skills y servidores MCP. `data/` guarda
  memoria y preferencias persistentes; `logs/` contiene los logs del motor.

## Requisitos y puesta en marcha

Se necesita Python, las dependencias de [`requirements.txt`](requirements.txt)
y una compilación de llama.cpp que incluya `llama-server`. El modelo GGUF debe
estar disponible localmente o en una unidad accesible.

1. Instala las dependencias desde la raíz del proyecto:

   ```powershell
   python -m pip install -r requirements.txt
   ```

2. Edita [`app/nucleo/config.py`](app/nucleo/config.py):

   - `LLAMA_SERVER_PATH`: ruta al ejecutable `llama-server`.
   - `MODELOS_DIR`: carpeta raíz de los GGUF.
   - `AGENTES_DIR`: carpeta de configuraciones YAML de agentes.
   - `LLAMA_PUERTO`: puerto local de `llama-server` (por defecto, `8080`).
   - `ESPERA_INICIO`: tiempo máximo para esperar a que el motor esté listo.
   - `LLAMA_ROCM_RUNTIME_DIR`: carpeta `bin` del runtime ROCm/TheRock, o `None`
     si no se necesita. Se agrega al `PATH` únicamente del proceso del motor.
   - `DATA_DIR`, `LOG_DIR`, `MCP_CONFIG_PATH` y `SKILLS_DIR`: almacenamiento y
     configuración local. Las rutas relativas se resuelven desde la raíz del
     repositorio.

3. Crea uno o más archivos `.yaml` dentro de `AGENTES_DIR`. Ejemplo:

   ```yaml
   id: desarrollador
   nombre: Agente de desarrollo
   descripcion: Asistente local de programación
   modelo: qwen3.5-4b-Q4_K_M
   perfil_prompt: desarrollo
   system_prompt: Responde en español y explica las decisiones técnicas.
   forzar_parametros: false
   skills:
     - memoria
   parametros:
     temperature: 0.6
     max_tokens: 2048
   motor:
     ctx_size: 8192
     parallel: 1
     gpu_layers: 99
     extra_args:
       - --jinja
   ```

   `modelo` admite el nombre de archivo con o sin `.gguf`, una ruta relativa a
   `MODELOS_DIR` o una ruta absoluta. Si se usa solo el nombre, se busca en
   subcarpetas; las coincidencias múltiples requieren una ruta explícita.
   Los YAML se leen en cada solicitud. Cambiar el modelo o las opciones del
   motor provoca su reinicio ordenado en la siguiente solicitud.

4. Inicia el API con un worker:

   ```powershell
   granian --interface asgi --workers 1 app.main:app
   ```

   El servidor de inferencia se inicia bajo demanda con la primera solicitud
   que lo necesita. `POST /agents/{id}/start` permite precargarlo. La aplicación
   solo detiene el proceso de `llama-server` que ella misma inició.

El motor es un proceso único compartido. Las solicitudes compatibles con el
mismo agente pueden concurrir; un cambio de modelo u opciones espera a que
finalicen las solicitudes activas antes de reiniciarlo. No inicies varias
réplicas ASGI para compartir el mismo puerto y motor.

### Autenticación

La autenticación es opcional. Para exigir una API key, define `API_KEY` en el
entorno **antes** de iniciar el servidor; por ejemplo, en PowerShell:

```powershell
$env:API_KEY = "configura-una-clave-local"
granian --interface asgi --workers 1 app.main:app
```

Cuando está configurada, las rutas requieren
`Authorization: Bearer <clave>`, excepto `GET /` y `GET /health`. No guardes la
clave en el repositorio. Incluso sin API key, mantén el API enlazado a una
interfaz local y no lo expongas directamente a redes no confiables.
Además, las operaciones de administración MCP y descarga de modelos requieren
que `API_KEY` esté configurada.

## Configuración de agentes

Cada agente corresponde a un archivo `.yaml` o `.yml`. Se aceptan estos campos:

| Campo | Función |
| --- | --- |
| `id` | Identificador que el cliente envía como `model`. |
| `nombre`, `descripcion` | Metadatos opcionales. |
| `modelo` | Modelo GGUF que usará llama.cpp. |
| `parametros` | Parámetros predeterminados de generación. |
| `motor` | Opciones de arranque de llama-server. |
| `perfil_prompt` | Perfil incorporado: `desarrollo` o `trabajo`. |
| `system_prompt` | Instrucción adicional del sistema. |
| `forzar_parametros` | Si es `true`, los parámetros del agente prevalecen sobre los del cliente. |
| `skills` | IDs de skills a activar por defecto para este agente. |

Las opciones de `motor` incluyen `ctx_size`, `batch_size`, `ubatch_size`,
`parallel`, `threads`, `threads_batch`, `gpu_layers`, `cache_type_k`,
`cache_type_v`, `flash_attn` y `extra_args`. `extra_args` no puede cambiar el
modelo, host ni puerto que administra el API, ni incluir opciones que ya se
administran mediante los campos tipados de `motor`. `gpu_layers` configura capas a
descargar, pero no garantiza por sí solo que el runtime o el dispositivo estén
disponibles; revisa los logs del motor para diagnosticar el backend.

Los parámetros del agente son valores predeterminados. Si
`forzar_parametros` es `false`, el cliente puede enviar parámetros admitidos y
sobrescribirlos. `max_tokens`/`max_completion_tokens` siempre se limita al
menor valor entre el cliente y el máximo configurado en el agente.

## API

### Salud y modelos

| Método y ruta | Descripción |
| --- | --- |
| `GET /` | Identifica la aplicación. |
| `GET /health` | Comprueba que el API responde; no comprueba el motor. |
| `GET /agents` | Lista agentes y configuración pública. |
| `GET /agents/{id}` | Consulta un agente. |
| `POST /agents/{id}/start` | Precarga su modelo. |
| `GET /v1/models` | Lista agentes en el formato de modelos OpenAI. |
| `GET /v1/models/{id}` | Consulta un agente en ese formato. |
| `GET /models` | Lista archivos GGUF disponibles en `MODELOS_DIR`. |
| `GET /models/{id}` | Consulta un GGUF por nombre (sin extensión). |
| `POST /models/download` | Descarga un GGUF público de Hugging Face. |

El `id` de `/v1/models` es el del agente, no el nombre del archivo GGUF.
Consultar los listados no carga un modelo.
La descarga recibe `repo_id`, `filename` y opcionalmente `revision`:

```json
{
  "repo_id": "usuario/repositorio",
  "filename": "modelo-Q4_K_M.gguf",
  "revision": "main"
}
```

Solo sigue redirecciones HTTPS hacia dominios de Hugging Face. Requiere
`API_KEY`, no sobrescribe archivos existentes, comprueba la firma `GGUF` y está
limitada por `MODELOS_MAX_DESCARGA_BYTES` (100 GiB por defecto). La respuesta
se envía al terminar la descarga; no inicia la carga del modelo.

### Chat compatible con OpenAI

`POST /v1/chat/completions` recibe `model` (ID del agente), `messages` y
`stream` opcional. Acepta los roles conversacionales y parámetros de generación
validados, incluidos `temperature`, `top_p`, `stop`, `seed`, `n`, penalizaciones
y opciones de formato/logprobs soportadas por la ruta. Los campos desconocidos
se rechazan en vez de ignorarse.

Con `stream: true`, la respuesta es SSE. `stream_options.include_usage`
controla la inclusión de métricas; si se omite, el API solicita su inclusión.
Las herramientas proporcionadas en `tools` se reenvían al modelo y sus llamadas
se devuelven al cliente; no se ejecutan como herramientas arbitrarias del
servidor.

Se puede enviar `skills` para activar skills habilitadas en una solicitud. Si
no se envía, se usan las configuradas en el agente. Las herramientas internas
de skills se ejecutan en el servidor con un límite de seis rondas. Si se combina
con streaming, esas rondas se resuelven primero y luego se emite un flujo SSE
sintético.

La compactación es opt-in mediante `compactar_contexto: true`. Requiere
`motor.ctx_size` en el YAML; el contexto por ranura se calcula como
`ctx_size // parallel`. Si el historial supera el umbral
`COMPACTACION_UMBRAL` de `app/nucleo/config.py`, se resumen turnos antiguos de
texto, conservando el prefijo de instrucciones y los dos turnos de usuario más
recientes. No compacta historiales con herramientas o contenido multimodal que
no pueda preservar de forma segura. La respuesta JSON incluye
`contexto_compactado`; en streaming se emite además el evento SSE nombrado
`contexto_compactado`. Si no puede producir un resumen seguro que deje margen,
la solicitud falla sin alterar el historial recibido.

### Completions

`POST /v1/completions` recibe `model`, `prompt` (texto o lista de textos) y
opcionalmente `stream`, parámetros de generación y límites de tokens. Devuelve
el formato de completions de llama-server; el streaming utiliza SSE.

### Agentes, sistema y motor

| Método y ruta | Descripción |
| --- | --- |
| `GET /system/status` | Estado general, recursos, número de agentes y estado del motor. |
| `GET /system/resources` | Consulta CPU, RAM y telemetría GPU disponible sin iniciar el motor. |
| `GET /engine/status` | Estado del proceso de llama-server administrado por el API. |
| `POST /engine/stop` | Detiene el motor tras esperar las solicitudes activas. |

Las métricas de CPU y RAM se obtienen mediante `psutil`. La telemetría GPU se
consulta bajo demanda con `amd-smi` (incluido en el runtime ROCm si está
disponible) o `nvidia-smi`; si no se encuentra una herramienta compatible, la
respuesta informa que la telemetría no está disponible. Estas consultas no
cargan modelos ni ejecutan inferencia.

### Memoria

La memoria se almacena en SQLite bajo `DATA_DIR`, separada por agente y tipo
(`corto` o `largo`). La búsqueda actual es textual; no usa embeddings ni ofrece
búsqueda semántica.

| Método y ruta | Descripción |
| --- | --- |
| `GET /agent/memory?agente=...&tipo=...&limite=...&desplazamiento=...` | Lista recuerdos. |
| `POST /agent/memory` | Guarda `{agente?, contenido, tipo?, metadatos?}`. |
| `GET /agent/memory/{id}` | Consulta un recuerdo. |
| `PATCH /agent/memory/{id}` | Actualiza contenido, tipo o metadatos. |
| `DELETE /agent/memory/{id}` | Elimina un recuerdo. |
| `POST /agent/memory/search` | Busca `{agente?, consulta, tipo?, limite?}` por texto. |

### Skills

Las skills se describen con YAML en `SKILLS_DIR`; el servidor valida el catálogo
y solo ejecuta las herramientas implementadas y permitidas. La skill inicial
`memoria` ofrece `memoria_buscar` y `memoria_guardar`; no ejecuta shell ni código
arbitrario. Las preferencias de habilitación se guardan en SQLite.

| Método y ruta | Descripción |
| --- | --- |
| `GET /agent/skills` | Lista skills y estado de habilitación. |
| `GET /agent/skills/{id}` | Consulta una skill. |
| `PATCH /agent/skills/{id}` | Habilita o deshabilita con `{ "habilitada": true }`. |
| `POST /agent/skills/execute` | Ejecuta una herramienta declarada por una skill. |

### MCP

Los servidores MCP se declaran de antemano en `MCP_CONFIG_PATH` (por defecto,
`config/mcp.yaml`) y se conectan por stdio. El API no acepta comandos MCP
arbitrarios desde solicitudes. La configuración local sí puede iniciar el
comando especificado: registra solo programas y argumentos de confianza.
Configura `API_KEY` para administrar o invocar servidores MCP.

| Método y ruta | Descripción |
| --- | --- |
| `GET /agent/mcp` | Lista los servidores registrados y verifica conexiones activas. |
| `POST /agent/mcp` | Conecta `{ "id": "servidor-configurado" }`. |
| `POST /agent/mcp/{id}/disconnect` | Desconecta un servidor. |
| `GET /agent/mcp/{id}/tools` | Consulta herramientas. |
| `POST /agent/mcp/{id}/tools/call` | Invoca una herramienta registrada. |
| `GET /agent/mcp/{id}/resources` | Consulta recursos. |
| `POST /agent/mcp/{id}/resources/read` | Lee un recurso por URI. |
| `GET /agent/mcp/{id}/prompts` | Consulta prompts. |
| `POST /agent/mcp/{id}/prompts/get` | Obtiene un prompt. |

### Embeddings pendientes

`POST /v1/embeddings` está reservado y responde `501`. Los embeddings y la
búsqueda semántica quedan diferidos para una tarea futura.

## Logs y almacenamiento

- Los logs rotativos de `llama-server` se escriben en `LOG_DIR`. Se utilizan
  para diagnosticar carga del modelo, uso de GPU y métricas que el motor reporte.
- Los recuerdos y el estado de habilitación de skills se almacenan bajo
  `DATA_DIR`. Mantén esas bases locales y respáldalas según tus necesidades.
- `data/` y `logs/` son datos de ejecución, no configuración versionada.

## Pruebas

Cuando quieras validar el proyecto, ejecuta desde la raíz:

```powershell
python -m unittest discover -s tests
```

Las pruebas unitarias no requieren cargar un modelo ni iniciar el motor real.
Las pruebas de integración que inicien `llama-server` deben coordinarse aparte
para no interferir con otros usos de la GPU.
