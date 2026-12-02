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

2. Revisa [`app/nucleo/config.py`](app/nucleo/config.py). Selecciona
   automáticamente el ejecutable incluido y la carpeta de modelos según el
   sistema operativo: `M:\LLMs` en Windows y `/home/game150/LLMs` en Linux.
   Si tus modelos están en otra ubicación, cambia `MODELOS_DIR`. También puedes
   ajustar:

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
   subcarpetas; las coincidencias múltiples requieren una ruta explícita. Las
   rutas configuradas aceptan `/` y `\` como separadores; las rutas absolutas
   deben corresponder al sistema operativo del servidor.
   Los YAML se leen en cada solicitud. Cambiar el modelo o las opciones del
   motor provoca su reinicio ordenado en la siguiente solicitud.

4. En Windows, inicia el API desde la raíz con el entorno virtual `.venv`
   ya instalado:

   ```powershell
   .\iniciar-servidor.cmd
   ```

   El lanzador escucha en `127.0.0.1:8000`, permanece en primer plano y se
   detiene con `Ctrl+C`. Hereda `API_KEY` del entorno si está definida. No
   instala dependencias ni carga un modelo al arrancar.

   También puedes iniciar el API manualmente con un worker:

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

En Linux, `iniciar-servidor.sh` carga `API_KEY` desde `.env` en la raíz del
proyecto si no está definida en el entorno y no inicia el servidor si la clave
está ausente o vacía. El archivo está excluido de Git.

Cuando está configurada, las rutas requieren
`Authorization: Bearer <clave>`, excepto `GET /` y `GET /health`. No guardes la
clave en el repositorio. El lanzador Linux escucha en la interfaz de red
configurada y por eso exige una clave antes de arrancar. En otros modos de
ejecución, no expongas el API a redes no confiables sin autenticación.
Además, las operaciones de administración MCP y descarga de modelos requieren
que `API_KEY` esté configurada.

### CLI interactivo

Con el API en ejecución, inicia el cliente desde la raíz del proyecto:

```powershell
.\chat-cli.cmd
```

En Linux puedes ejecutar:

```sh
bash ./chat-cli.sh
```

Dentro del CLI, escribe la URL del servidor o acepta la dirección local
propuesta; después elige un agente de la lista. Si el servidor pide autenticación,
el CLI solicita la API key sin mostrarla ni guardarla. El primer mensaje puede
cargar el motor y usar GPU; elegir el agente no lo precarga.

En Linux, el lanzador propone por defecto la misma dirección de red que usa
`iniciar-servidor.sh`. Opcionalmente, `SERVIDOR_URL` cambia la dirección propuesta; `--server URL`
omite la pregunta. El lanzador Linux carga `API_KEY` desde `.env` si no está
definida en el entorno. Una clave del entorno solo se envía al servidor
predeterminado o al indicado explícitamente con `--server`; si eliges otra URL,
se solicita una clave cuando sea necesaria. Una conexión HTTP sin TLS no cifra
la clave ni los mensajes; usa solo redes confiables o HTTPS. `/agent` permite
cambiar de agente después; `--agent ID` es opcional y omite el selector. El cliente muestra
y alterna skills habilitadas con `/skills`, y selecciona un workspace mediante
`/workspace`. Sin ID, los menús de agente, skills y workspace permiten elegir
por número o ID, o cancelar con Enter, `/cancelar` o `/cancel`. También se pueden usar los
alias en español `/agente`, `/habilidades` y `/espacio`.
`/compact on` o `/compactar activar` solicita compactación; está desactivada por defecto.
`/retry` requiere confirmación porque una repetición puede ejecutar de nuevo
skills. Mientras haya un turno pendiente se pueden ajustar skills, workspace y
compactación; el reintento usa los ajustes actuales tras confirmar y podría
repetir efectos de la solicitud anterior. Para enviar varias líneas, usa `/paste`
o `/pegar` y termina con `/fin` o `/end` en una línea aparte; `/cancelar` o
`/cancel` descarta lo escrito. Tras un fallo, `/discard` descarta
solo el mensaje pendiente y conserva la conversación anterior; no deshace las
skills que ya se hayan ejecutado. `/new` y `/exit` piden confirmación antes de
perder el historial. `/ayuda` muestra todos los alias en español; los comandos
originales en inglés siguen disponibles.

El historial vive solo en memoria y se pierde al salir. El CLI no ejecuta
herramientas locales, comandos ni acciones MCP: envía el chat a la API, donde
las skills conservan sus validaciones y límites. No inicia ni detiene el motor
de forma explícita, pero el primer mensaje puede hacer que la API lo inicie bajo
demanda. No se incluyen todavía guardado de sesiones ni adjuntos de imágenes.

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
`contexto_compactado`. Los mensajes devueltos conservan las instrucciones del
cliente, sin incluir las instrucciones internas agregadas por el servidor, por
lo que pueden reutilizarse en el siguiente turno sin duplicarlas. Si no puede
producir un resumen seguro que deje margen,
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
y solo ejecuta las herramientas implementadas y permitidas. `memoria` ofrece
`memoria_buscar` y `memoria_guardar`. `archivos` ofrece `archivos_listar`,
`archivos_leer`, `archivos_glob`, `archivos_buscar` y `archivos_grep`, limitadas
a los directorios registrados en
[`config/workspaces.yaml`](config/workspaces.yaml). Cada entrada tiene un `id`,
un nombre y una ruta (relativa a ese YAML o absoluta); el cliente selecciona el
`workspace_id` en cada petición de chat. El modelo solo recibe el nombre/id y
opera con rutas relativas; nunca elige una raíz arbitraria. `GET /agent/workspaces`
lista ids y nombres sin exponer las rutas físicas. El listado se limita a 200
entradas y la lectura a texto UTF-8 de 128 KiB y 500 líneas. Las rutas absolutas
y los enlaces que salen del workspace seleccionado se rechazan. Las herramientas
de `archivos` requieren `API_KEY`. Activa `archivos` en `skills` dentro del YAML
de un agente, o solicítala con `"skills": ["archivos"]` en una petición de chat
que incluya un `workspace_id` registrado. En el CLI, seleccionar un workspace no
activa la skill: usa `/habilidades` para activar `archivos` si aún no está activa.
El modelo puede equivocarse o inventar resultados; no consideres una acción
realizada si no se ejecutó la herramienta correspondiente. Ninguna
skill ejecuta shell ni código arbitrario. Las preferencias de habilitación se
guardan en SQLite. Protege el API con `API_KEY` antes de habilitarlo en una red
compartida. El log de consola registra las herramientas ejecutadas correctamente
y los fallos esperados con el agente, la skill y el nombre de la herramienta, sin
incluir argumentos ni resultados. `archivos_glob` explora hasta 5.000 entradas y
devuelve hasta 200 rutas por patrón. `archivos_buscar` busca texto literal
(insensible a mayúsculas por defecto), hasta 500 archivos, 256 KiB por archivo,
16 MiB por búsqueda y 100 coincidencias, con fragmentos de hasta 240 caracteres.
Las tres evitan enlaces simbólicos y excluyen `.git`, entornos virtuales,
`node_modules` y `__pycache__`; las búsquedas informan cuántos archivos omitieron.
`archivos_grep` busca líneas con expresiones regulares (sensible a mayúsculas por
defecto), con patrón máximo de 256 caracteres, un presupuesto de 2 segundos,
los mismos límites de exploración y hasta 100 coincidencias. Usa el motor
`regex`, que aplica timeout a cada búsqueda; los resultados indican si el límite
de tiempo se agotó.

La skill `web` ofrece `web_search` y `web_fetch`. Para buscar, configura
`searxng_url` en [`config/skills/web.yaml`](config/skills/web.yaml) con la URL
base de tu instancia SearXNG confiable, por ejemplo `http://servidor:8080`.
La instancia debe habilitar el formato JSON en su propia configuración. Las
consultas se envían a SearXNG y pueden llegar a sus motores de búsqueda:
no incluyas información privada o credenciales.
Si SearXNG está detrás de Nginx Proxy Manager y no conoces la URL, consulta el
dominio configurado para su proxy host en la administración de Nginx Proxy
Manager. La URL debe ser accesible desde el servidor que ejecuta esta API.

Activa `web` con `/habilidades web` en el CLI. Puedes pedir una investigación
con fuentes: el agente puede buscar y luego leer las páginas encontradas.
`web_search` devuelve hasta 10 títulos, URLs y extractos; si la instancia no
está configurada o rechaza JSON, informa el error.

`web_fetch` admite hosts públicos sin configurar una lista cuando
`dominios_permitidos` está vacío. Para restringirlo, agrega hosts exactos a esa
lista; no admite comodines. Esta política también se aplica a redirecciones.
La herramienta solo acepta HTTP/HTTPS en puertos estándar, rechaza direcciones
no públicas y conecta a una IP validada conservando el nombre para TLS; sigue
como máximo 5 redirecciones. Admite HTML, texto y JSON, con límites de 512 KiB
y 16.000 caracteres extraídos. No envía cookies ni credenciales y no usa
proxies del entorno. Las páginas y resultados son datos no confiables.

| Método y ruta | Descripción |
| --- | --- |
| `GET /agent/workspaces` | Lista los workspaces configurados sin revelar sus rutas. |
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
