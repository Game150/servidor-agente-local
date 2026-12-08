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

Se necesita Python 3.10 o posterior, las dependencias de [`requirements.txt`](requirements.txt)
y una compilación de llama.cpp que incluya `llama-server`. El modelo GGUF debe
estar disponible localmente o en una unidad accesible.

1. Prepara el entorno desde la raíz del proyecto:

   En Windows:

   ```powershell
   .\preparar-entorno.cmd
   ```

   En Linux:

   ```sh
   bash ./preparar-entorno.sh
   ```

   Los scripts crean `.venv` en Windows o `.venv-linux` en Linux, o reutilizan
   el entorno existente. Instalan o actualizan las dependencias según
   `requirements.txt` y comprueban su compatibilidad. Puedes ejecutarlos otra
   vez para actualizar; detén antes el servidor y el CLI que usen ese entorno.
   Requieren Python y acceso al índice de paquetes; en Linux puede ser necesario
   instalar el paquete de `venv` correspondiente a tu distribución. No instalan
   Python, llama.cpp ni modelos. Si un entorno existente está incompleto, el
   script informa el error sin borrarlo.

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

### Servidor Linux en segundo plano

Instala `screen` si aún no está disponible (en Debian o Ubuntu,
`sudo apt install screen`). Con el entorno Linux y `API_KEY` configurados,
inicia el servidor desde la raíz del proyecto:

```sh
sh ./iniciar-servidor-screen.sh
```

El script ejecuta `iniciar-servidor.sh` en una sesión llamada
`servidor-agente-local` y no crea otra si ya existe una sesión coincidente del
mismo usuario. No inicia ni detiene servidores ejecutados fuera de esa sesión;
comprueba que el puerto no esté ocupado antes de iniciarlo. La creación de la
sesión no garantiza que la API esté lista: consulta su salida con
`screen -r servidor-agente-local` y verifica `curl http://192.168.10.254:8000/health`.
Si el lanzador falla, el mensaje queda en la sesión hasta pulsar Enter.

Dentro de `screen`, pulsa `Ctrl+A` y después `D` para separarte sin detener el
servidor. Para detenerlo, vuelve a la sesión y pulsa `Ctrl+C`. Cerrar SSH no lo
detiene, pero `screen` no reinicia el servidor tras reiniciar la máquina.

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

### Límite del cuerpo HTTP

Las rutas que leen JSON limitan el cuerpo recibido a 10 MiB (10 485 760 bytes)
por defecto; si se supera, responden `413` en formato de error OpenAI. Para
cambiarlo, define `MAX_CUERPO_BYTES` como un entero positivo en el entorno
antes de iniciar el servidor. Un valor inválido impide el arranque.
`app/nucleo/config.py` lee las variables del entorno, no carga `.env` por sí
mismo; el lanzador Linux carga `.env` solo cuando `API_KEY` no está definida.

### CLI interactivo

Con el API en ejecución, inicia el cliente desde la raíz del proyecto:

```powershell
.\chat-cli.cmd
```

En Linux puedes ejecutar:

```sh
bash ./chat-cli.sh
```

Para ver una conversación de ejemplo sin iniciar el servidor, ejecuta
`python cli/demo_visual.py`. En terminales UTF-8 interactivas la entrada usa un
recuadro que crece con el texto. `--simple` o `CLI_SIMPLE=1` usa bordes ASCII y
una entrada sin recuadro dinámico; también se activa si la salida no es UTF-8.
Con `NO_COLOR` o sin TTY se usa una presentación simple sin recuadro dinámico.
La demo también acepta `--simple`. Los mensajes, el código, las tablas y los
avisos usan los mismos componentes en la demo y en el chat; el ancho de lectura
se limita a 100 columnas y se ajusta al tamaño disponible. La barra de estado
queda debajo de la entrada.
`python cli/demo_visual.py --svg demo.svg` exporta la demostración, incluido el
recuadro de entrada mostrado, como un archivo SVG.

Dentro del CLI, escribe la URL del servidor o acepta la dirección local
propuesta; después elige un agente de la lista. Si el servidor pide autenticación,
el CLI solicita la API key sin mostrarla ni guardarla. El primer mensaje puede
cargar el motor y usar GPU; elegir el agente no lo precarga.
La API key utilizada por el CLI debe contener solo caracteres ASCII imprimibles.

En Linux, el lanzador propone por defecto la misma dirección de red que usa
`iniciar-servidor.sh`. Opcionalmente, `SERVIDOR_URL` cambia la dirección propuesta; `--server URL`
omite la pregunta. El lanzador Linux carga `API_KEY` desde `.env` si no está
definida en el entorno. Una clave del entorno solo se envía al servidor
predeterminado o al indicado explícitamente con `--server`; si eliges otra URL,
se solicita una clave cuando sea necesaria. Una conexión HTTP sin TLS no cifra
la clave ni los mensajes; usa solo redes confiables o HTTPS. `/agent` permite
cambiar de agente después; `--agent ID` es opcional y omite el selector. Al iniciar se
activan las skills habilitadas en el servidor; `--skill ID` permite elegirlas
explícitamente y se puede repetir. El cliente muestra
y alterna skills habilitadas con `/skills`, y selecciona un workspace mediante
`/workspace`. Sin ID, los menús de agente, skills y workspace permiten elegir
por número o ID, o cancelar con Enter, `/cancelar` o `/cancel`. También se pueden usar los
alias en español `/agente`, `/habilidades` y `/espacio`.
El modo inicial es `agente`; usa `/modo planificacion` o `/modo agente` para
cambiarlo. Ambos permiten buscar en archivos, consultar la web y usar memoria
cuando esas skills estén activas; solo se guarda memoria cuando se solicita.
Planificación no ofrece herramientas de edición. En agente, la creación y edición
de archivos requieren una sesión persistente y la aprobación explícita del usuario.
No se ejecutan comandos ni pruebas automáticamente.

El workspace es opcional para conversar. Sin uno, las herramientas de archivos no
están disponibles y el agente debe pedir su selección cuando las necesite. Si
se necesita trabajar con archivos en una sesión, selecciona el workspace antes
de crearla: no se puede cambiar durante esa sesión.
`/compact on` o `/compactar activar` solicita compactación; está desactivada por defecto.
`/retry` requiere confirmación porque una repetición puede ejecutar de nuevo
skills. Mientras haya un turno pendiente se pueden ajustar skills, workspace y
compactación; el reintento usa los ajustes actuales tras confirmar y podría
repetir efectos de la solicitud anterior. Para enviar varias líneas, usa `/paste`
o `/pegar` y termina con `/fin` o `/end` en una línea aparte; `/cancelar` o
`/cancel` descarta lo escrito. Tras un fallo, `/discard` descarta
solo el mensaje pendiente y conserva la conversación anterior; no deshace las
skills que ya se hayan ejecutado. `/new` y `/exit` piden confirmación antes de
perder el historial. `/clear` o `/limpiar` limpia solo la pantalla y conserva
el contexto, la sesión y los turnos pendientes; usa `/new` para iniciar otra
conversación. `/ayuda` muestra todos los alias en español; los comandos
originales en inglés siguen disponibles.

Si interrumpes el streaming con Ctrl+C y llegó texto parcial, puedes mantenerlo
en el historial con `m` o descartarlo con `d`. Si lo descartas, el mensaje del
usuario queda pendiente para `/retry` o `/discard`; las skills ya ejecutadas
no se deshacen. Sin texto parcial el turno también queda pendiente.

En una terminal interactiva, Tab completa comandos y opciones ya cargadas;
Enter envía y Alt+Enter (o Esc y Enter) inserta una línea. Ctrl+C limpia la
entrada y Ctrl+D solicita salir. La barra inferior muestra la selección actual
y los tokens de la última respuesta. El historial de entradas se guarda en
`%LOCALAPPDATA%\servidor-agente-local` en Windows y en
`~/.local/share/servidor-agente-local` en Linux; puede contener información
sensible. Si no puede guardarse, el CLI continúa sin persistirlo. Sin TTY se
mantiene la entrada habitual.

Por defecto, el historial vive solo en memoria y se pierde al salir. El CLI no ejecuta
herramientas locales, comandos ni acciones MCP: envía el chat a la API, donde
las skills conservan sus validaciones y límites. No inicia ni detiene el motor
de forma explícita, pero el primer mensaje puede hacer que la API lo inicie bajo
demanda. No se incluyen adjuntos de imágenes.

### Sesiones persistentes

Las sesiones son optativas y requieren que el servidor tenga `API_KEY`
configurada. Selecciona agente, modo, skills y, si lo necesitas, workspace antes
de usar `/sesion crear` en una conversación vacía. Usa `/sesion listar` y `/sesion abrir ID` para
retomarla, `/plan` para consultar su plan y `/sesion eliminar ID` para borrarla
tras confirmar. `/nuevo` abandona la sesión activa sin borrar la copia guardada.
El agente, el modo, las skills y el workspace de una sesión no se cambian desde
el CLI; usa `/nuevo` para elegir otro modo antes de crear una nueva sesión.

En una sesión, el agente dispone de herramientas para publicar un plan y
preguntar al usuario. Cuando pregunta mediante la herramienta, la sesión queda
en espera; el siguiente mensaje se entrega como respuesta y continúa la tarea
con el historial de las herramientas anteriores. El plan se muestra al terminar
cada solicitud, no en tiempo real. La calidad del plan y el uso de estas
herramientas dependen de que el modelo admita llamadas de herramientas y las
utilice correctamente. Los turnos de sesión no tienen streaming ni admiten la
compactación actual; los historiales largos pueden agotar el contexto.

Las sesiones se guardan en `DATA_DIR/sesiones.sqlite3`, incluyendo mensajes,
argumentos y resultados de herramientas, que pueden contener datos sensibles.
No hay aislamiento por usuario: cualquier cliente autorizado con la misma
`API_KEY` puede leerlas o borrarlas. Protege el directorio, la clave y la
conexión; HTTP sin TLS no cifra estos datos. Un fallo o reinicio durante una
ejecución la marca como interrumpida y no la repite automáticamente, pues alguna
skill ya podría haber producido efectos. Revisa sus resultados antes de iniciar
otra tarea; una sesión interrumpida puede consultarse o eliminarse.

### Creación y edición con aprobación

En Windows o un servidor POSIX compatible (por ejemplo Linux), una sesión con la skill
`archivos` activa y un workspace seleccionado puede proponer crear un archivo
UTF-8 o reemplazar una coincidencia exacta y única en uno existente. Las
carpetas de destino deben existir; no se crean carpetas, no se borran archivos
y no se ejecutan comandos. La creación no sobrescribe archivos existentes.
Los archivos y el resultado están limitados a 128 KiB.

El CLI muestra el diff completo y espera `/aprobar` o `/rechazar`, con
confirmación. La propuesta queda guardada si se cierra el CLI; ábrela con
`/sesion abrir ID` para revisarla. Solo la aprobación explícita aplica el
cambio; responder «sí» como mensaje no lo aprueba. Si se rechaza, el agente
recibe el resultado y continúa. Si el archivo o la carpeta cambian entre la
vista previa y la aprobación, la operación falla sin aplicarse; una ejecución
interrumpida no se repite automáticamente. No modifiques archivos al mismo
tiempo que se está aplicando una aprobación: las ediciones del agente se
coordinan entre sí en el mismo servidor, pero otras aplicaciones o servidores
no usan necesariamente ese bloqueo y podrían escribir entre la última
comprobación y el reemplazo.

No se aceptan rutas absolutas, rutas que escapen del workspace, enlaces
simbólicos ni carpetas excluidas como `.git`, entornos virtuales y
`node_modules`. En Windows también se rechazan junctions, otros puntos de
reanálisis, nombres reservados y flujos alternativos. El reemplazo es atómico.
En POSIX conserva los permisos Unix, pero puede cambiar el inodo, propietario,
ACL o atributos extendidos. En Windows conserva propietario, grupo y DACL de
un archivo editado; otros atributos, flujos alternativos o auditorías pueden
perderse. Si el sistema de archivos o los permisos no permiten aplicar estas
protecciones, se rechaza el cambio.
El historial y la vista previa se guardan en la base de sesiones, por lo que
pueden contener contenido sensible. La misma API key autoriza consultar y
aprobar propuestas desde cualquier cliente autorizado.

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
sintético al finalizar la generación: no hay streaming real de tokens. Si una
respuesta del modelo mezcla llamadas internas y del cliente en un mismo lote,
se rechaza con `502` sin ejecutar ninguna de ellas.

El campo opcional `modo` acepta `agente` o `planificacion`. Sin workspace,
estos modos no ofrecen herramientas de archivos. Planificación solo admite
las herramientas de lectura, web y memoria reconocidas; no ofrece edición.
Si se omite `modo`, se conserva el comportamiento anterior de la API.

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

### API de sesiones

| Método y ruta | Descripción |
| --- | --- |
| `POST /agent/sessions` | Crea una sesión con `agente` y opcionalmente `skills`, `workspace_id` y `modo` (`agente` o `planificacion`). |
| `GET /agent/sessions` | Lista hasta 100 sesiones recientes. |
| `GET /agent/sessions/{id}` | Consulta estado, mensajes, plan y pregunta pendiente. |
| `POST /agent/sessions/{id}/turn` | Envía `{ "mensaje": "..." }` o responde una pregunta pendiente. |
| `POST /agent/sessions/{id}/approval` | Aprueba o rechaza la propuesta pendiente con `{ "id": "...", "aprobada": true/false }`. |
| `DELETE /agent/sessions/{id}` | Elimina una sesión que no esté ejecutándose. |

Solo se permite un turno a la vez por sesión. Los estados son `lista`,
`ejecutando`, `esperando`, `aprobacion` e `interrumpida`. La sesión conserva los resultados
de herramientas y el plan; no se reanudan automáticamente ejecuciones
interrumpidas. Si se omite `skills`, se usan los valores actuales del agente en
cada turno. Estos endpoints requieren `API_KEY` y devuelven JSON completo.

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
entradas y la lectura a texto UTF-8 de 128 KiB y 500 líneas por llamada.
`archivos_leer` devuelve `total_lineas` y `truncado`, que indica si quedan
líneas después del rango leído; pueden solicitarse en otra llamada. Las rutas absolutas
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
y los fallos esperados con el agente, la skill, el nombre de la herramienta,
el estado y una categoría de error, sin
incluir argumentos ni resultados. `archivos_glob` explora hasta 5.000 entradas y
devuelve hasta 200 rutas por patrón. `archivos_buscar` busca texto literal
(insensible a mayúsculas por defecto), hasta 500 archivos, 256 KiB por archivo,
16 MiB por búsqueda y 100 coincidencias, con fragmentos de hasta 240 caracteres
centrados cerca del inicio de la coincidencia. Los patrones glob de estas
búsquedas se interpretan con respecto a la carpeta indicada en `ruta`, cuya
opción predeterminada es la raíz del workspace.
Las tres evitan enlaces simbólicos y excluyen `.git`, entornos virtuales,
`node_modules` y `__pycache__`; las búsquedas informan cuántos archivos omitieron.
`archivos_grep` busca líneas con expresiones regulares (sensible a mayúsculas por
defecto), con patrón máximo de 256 caracteres, un presupuesto de 2 segundos,
los mismos límites de exploración y hasta 100 coincidencias. Usa el motor
`regex`, que aplica timeout a cada búsqueda; los resultados indican si el límite
de tiempo se agotó.

Los argumentos inválidos de herramientas internas y de interacción de sesión
se devuelven al modelo para que pueda corregirlos, sujetos a los límites de
rondas existentes. Los argumentos JSON malformados no se ejecutan; las
propuestas de edición siguen requiriendo aprobación.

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

### Funcionalidades retiradas

Los embeddings se retiraron en esta rama: `POST /v1/embeddings` está reservado
y responde `501`. También se retiraron `buscar_codigo` y la búsqueda semántica
de código con caché NumPy. Su recuperación queda pendiente como tarea de baja
prioridad; la búsqueda textual de archivos no sustituye la búsqueda semántica.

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
