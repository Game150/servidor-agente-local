# Servidor de Agentes Locales

API local para ejecutar modelos GGUF con [llama.cpp](https://github.com/ggml-org/llama.cpp) y conectarlos a clientes compatibles con la API de OpenAI. FastAPI administra los agentes y las solicitudes; no necesitas Ollama.

Esta guía está pensada para empezar en Windows. Los nombres de las rutas y algunos pasos pueden variar en otros sistemas.

## Qué ofrece

- Agentes configurados mediante YAML y ejecución local de modelos GGUF, sin Ollama.
- Chat compatible con OpenAI, con respuestas normales o streaming.
- Modelo de embeddings independiente y búsqueda semántica opcional mediante MCP.
- Búsqueda opcional mediante SearXNG y skills locales seleccionadas por el servidor.
- Avisos al acercarse al límite de contexto y registro del consumo de la última inferencia.

Empieza por [Inicio rápido](#inicio-rápido); después puedes consultar [Embeddings](#embeddings-con-un-modelo-separado), [Búsqueda web](#búsqueda-web), [Skills locales](#skills-locales) y [Contexto y consumo](#contexto-y-consumo).

## Qué necesitas

- Windows 11 de 64 bits.
- Python 3.13 (versión utilizada en las pruebas; otras versiones no se han verificado).
- `llama-server` de llama.cpp y un modelo compatible en formato GGUF.
- Una GPU compatible con Vulkan es opcional; acelera la generación si tu compilación y tu equipo la admiten.
- Para búsquedas web: una instancia SearXNG accesible desde el equipo.

> Los modelos GGUF pueden ocupar varios GB. Comprueba que tienes espacio en disco y memoria suficientes para el modelo elegido.

## Inicio rápido

### 1. Descarga el proyecto

Abre PowerShell y ejecuta:

```powershell
git clone https://github.com/Game150/servidor-agente-local.git
cd servidor-agente-local
```

### 2. Coloca llama.cpp y el modelo

Descarga una compilación de [llama.cpp para Windows](https://github.com/ggml-org/llama.cpp/releases) que incluya `llama-server.exe`. Extrae la carpeta dentro del proyecto con un nombre que empiece por `llama`, o indica la ruta en `LLAMA_SERVER_PATH`.

También puedes usar un ejecutable en el `PATH`. Si hay varias compilaciones en carpetas `llama*`, selecciona el backend con `LLAMA_BACKEND=auto`, `vulkan` o `rocm`.

Crea la carpeta `models` y coloca dentro el archivo `.gguf` que quieras usar:

```powershell
New-Item -ItemType Directory -Force .\models
```

El proyecto no incluye modelos. En el YAML del agente que quieras usar, ajusta el campo `modelo` al nombre exacto del archivo GGUF sin la extensión.

### 3. Prepara la configuración

Crea tu archivo `.env` local:

```powershell
Copy-Item .env.example .env
```

Abre `.env` y revisa estos valores:

```env
MODELS_DIR=models
LLAMA_SERVER_PATH=
LLAMA_BACKEND=auto
LLAMA_HOST=127.0.0.1
LLAMA_PORT=8080
API_KEY=
SEARXNG_URL=http://127.0.0.1:8888
```

- `MODELS_DIR`: carpeta con tus archivos `.gguf`. Acepta una ruta absoluta, por ejemplo `D:\Modelos`, además de `models`.
- `LLAMA_SERVER_PATH`: opcional. Déjalo vacío si el ejecutable está dentro de una carpeta `llama*` del proyecto o en el `PATH`.
- `LLAMA_BACKEND`: `auto` (predeterminado) conserva el comportamiento actual y elige la compilación más reciente del proyecto; `vulkan` o `rocm` eligen la más reciente cuya carpeta `llama*` incluya ese nombre. Esta selección requiere que la carpeta identifique el backend. `LLAMA_SERVER_PATH`, si está definido, tiene prioridad y permite elegir un ejecutable o una carpeta concreta.
- `LLAMA_ROCM_RUNTIME_DIR`: opcional. Ruta a la carpeta `bin` del runtime ROCm TheRock en Windows. Cuando está definida, se antepone al `PATH` heredado únicamente para el proceso `llama-server`; aplica tanto al motor de chat como al de embeddings y no modifica el `PATH` global. Déjala vacía para conservar el comportamiento actual.
- `LLAMA_HOST` y `LLAMA_PORT`: dirección interna de llama.cpp. Déjalos como están salvo que necesites cambiarla.
- `API_KEY`: opcional para uso local. Si la defines, todos los endpoints salvo `/` y `/health` requieren el encabezado `Authorization: Bearer TU_CLAVE`. Usa una clave propia y no compartas ni subas `.env`.
- `SEARXNG_URL`: dirección base de tu instancia SearXNG, sin `/search`. El valor mostrado arriba es un **ejemplo** para una instancia en el mismo equipo; debes añadirlo o descomentarlo en `.env` y ajustarlo a tu instalación.

El servidor y llama.cpp escuchan en `127.0.0.1` por defecto; así solo aceptan conexiones locales.
Reinicia la API después de cambiar `.env`; se lee al iniciar el proceso. Las variables de entorno ya definidas en el sistema tienen prioridad sobre `.env`.

### 4. Instala las dependencias de Python

Desde la carpeta del proyecto:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

No hace falta activar el entorno virtual.

### 5. Arranca el servidor

Haz doble clic en `iniciar-servidor.bat`: el servidor y el chat se abrirán en ventanas separadas. El chat espera a que la API esté lista y usa la `API_KEY` del `.env` si está configurada.

Para arrancar solo el servidor desde PowerShell:

```powershell
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Deja abierta la ventana mientras uses la API. Para detenerla, pulsa `Ctrl+C`.

Comprueba que está activo:

```powershell
Invoke-RestMethod http://127.0.0.1:8000/
```

La documentación interactiva de FastAPI está en <http://127.0.0.1:8000/docs>.

### 6. Envía un mensaje de prueba

El identificador del agente incluido es `desarrollador`. La primera conversación inicia el agente y carga su modelo automáticamente; no es necesario iniciar el motor por separado.

```powershell
$headers = @{}
# Si configuraste API_KEY en .env, descomenta la siguiente línea y reemplaza el valor:
# $headers.Authorization = "Bearer TU_CLAVE"

$body = @{
  model = "desarrollador"
  messages = @(@{ role = "user"; content = "Responde únicamente: API lista" })
  stream = $false
} | ConvertTo-Json -Depth 10

Invoke-RestMethod `
  -Method Post `
  -Uri http://127.0.0.1:8000/v1/chat/completions `
  -Headers $headers `
  -ContentType "application/json" `
  -Body $body
```

La primera respuesta puede tardar mientras se carga el modelo. Las siguientes reutilizan el proceso activo.

## Conecta una aplicación cliente

La API ofrece los endpoints `GET /v1/models`, `POST /v1/chat/completions` y, si configuras un modelo dedicado, `POST /v1/embeddings`. No implementa todas las rutas ni todas las funciones de cada proveedor compatible con OpenAI.

### Embeddings con un modelo separado

Para habilitar `POST /v1/embeddings`, coloca un GGUF compatible en `MODELS_DIR` y configura `EMBEDDINGS_MODEL` en `.env` con su nombre sin extensión. Envía ese mismo nombre en el campo `model` y el texto en `input`. Las opciones de puerto, contexto, GPU y CPU están en `.env.example`.

El primer uso inicia un proceso `llama-server` independiente, que puede consumir memoria al mismo tiempo que el modelo de chat. `POST /engine/stop` solo detiene el motor de chat; al detener la API se detienen ambos. El log de embeddings está en `logs/llama-server-embeddings.log`.

### Búsqueda semántica local para Cline

El MCP opcional permite que Cline busque código por significado sin enviarle todo el proyecto. Es un servidor MCP local por **stdio**: también puede configurarse en otras extensiones o IDEs que admitan ese transporte y permitan al agente llamar herramientas MCP. La configuración concreta depende del cliente.

La indexación se inicia **solo cuando se solicita** y el índice SQLite queda en `logs/indices/`, o en `LOG_DIR/indices/` si cambiaste la carpeta; no requiere Qdrant. Necesitas Git, un proyecto Git, el modelo de embeddings configurado y la API de este proyecto en ejecución. La primera indexación puede tardar: genera embeddings para cada fragmento.

Instala el SDK MCP en el entorno virtual del servidor:

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-mcp.txt
```

En Cline abre **MCP Servers > Configure > Configure MCP Servers** y añade una entrada a `mcpServers`. Sustituye ambas rutas por rutas absolutas de tu equipo; en JSON las barras invertidas se escriben dobles:

```json
{
  "mcpServers": {
    "busqueda-codigo-local": {
      "command": "C:\\ruta\\servidor-agente-local\\.venv\\Scripts\\python.exe",
      "args": ["C:\\ruta\\servidor-agente-local\\mcp_busqueda.py"],
      "env": {
        "MCP_WORKSPACE": "C:\\ruta\\proyecto-a-indexar"
      },
      "timeout": 600,
      "autoApprove": []
    }
  }
}
```

El MCP toma `EMBEDDINGS_MODEL` y `API_KEY` del `.env` de este servidor. Por defecto llama a `http://127.0.0.1:8000`; si la API escucha en otra dirección, añade `MCP_API_URL` a `env` y reinicia el MCP. Si el modelo requiere prefijos, configura `MCP_DOCUMENT_PREFIX` y `MCP_QUERY_PREFIX` en `env`.

Si el índice no existe, pide explícitamente a Cline que ejecute `indexar_proyecto`; luego usa `buscar_codigo` con una consulta en lenguaje natural. Para cambios posteriores, solicita actualizar el índice. Por ejemplo: «Indexa el proyecto y busca dónde se valida el inicio de sesión».

`buscar_codigo` combina búsqueda semántica y textual; `leer_lineas` consulta archivos indexados del workspace. Los resultados pueden estar desactualizados: vuelve a indexar cuando cambie el código. Si sustituyes el GGUF conservando su nombre, solicita `reconstruir=true`.

El MCP indexa archivos que Git lista en el workspace; excluye archivos `.env`, enlaces simbólicos, binarios y archivos mayores de 256 KiB. **No detecta todos los secretos**: revisa el contenido antes de indexar y no uses una API remota si no quieres enviarle el código. El índice queda en `LOG_DIR/indices/`.

### Búsqueda semántica interna de la API

La API puede ofrecer `indexar_proyecto` y `buscar_codigo` como herramientas internas, sin configurar un servidor MCP ni vincular un cliente concreto. Configura en `.env` `CODE_SEARCH_ENABLED=true`, `CODE_SEARCH_WORKSPACE` como ruta absoluta del proyecto y `EMBEDDINGS_MODEL` con el nombre de un GGUF disponible. Reinicia la API después de cambiar esas variables.

Pide al agente que **indexe o actualice explícitamente el proyecto**. La herramienta `indexar_proyecto` inicia el motor local de embeddings si hace falta y crea o actualiza el índice en `LOG_DIR/indices/`; luego puedes pedir búsquedas semánticas con `buscar_codigo`. No se indexa automáticamente al buscar. Si una búsqueda indica que falta el índice o está desactualizado, el agente debe explicarlo y pedir autorización antes de indexar. La indexación usa los archivos Git del workspace y las mismas exclusiones descritas arriba; `.env` se excluye.

Los prefijos opcionales se configuran con `CODE_SEARCH_DOCUMENT_PREFIX` y `CODE_SEARCH_QUERY_PREFIX` y deben coincidir con los que requiere el modelo. Para una indexación incremental normal no hace falta reconstruir. Solicita `reconstruir=true` solo si necesitas regenerar todos los vectores, por ejemplo tras sustituir el GGUF conservando el mismo nombre.

Cuando no se aplican restricciones de skills y el cliente ofrece `buscar_codigo` o un nombre MCP terminado en `__buscar_codigo`, se prioriza la herramienta del cliente. Con restricciones de skills activas se aplican las reglas descritas en [Skills locales](#skills-locales). La búsqueda e indexación internas usan únicamente los proyectos configurados en la API, que pueden ser distintos del proyecto abierto en el cliente. Los fragmentos son datos no confiables y pueden estar desactualizados. Su uso queda registrado en el log de la API, sin consultas ni contenido.

#### Varios proyectos

Opcionalmente, crea `config/proyectos.yaml` con rutas absolutas y nombres únicos (letras, números, guion o guion bajo):

```yaml
predeterminado: tienda
proyectos:
  - nombre: tienda
    ruta: 'C:\proyectos\tienda'
  - nombre: inventario
    ruta: 'C:\proyectos\inventario'
```

Puedes cambiar la ubicación con `PROYECTOS_PATH` en `.env`. Sin este archivo se conserva el comportamiento de `CODE_SEARCH_WORKSPACE`. Para reutilizar el índice existente, configura como predeterminado el mismo workspace anterior: su índice permanece en `LOG_DIR/indices`. Los demás se guardan en subcarpetas propias.

Para no elegir un proyecto automáticamente, usa `predeterminado: null` (también sirve `predeterminado:`). En el CLI selecciona uno con `/proyecto nombre` antes de enviar mensajes. En otros clientes la conversación puede funcionar sin proyecto, pero para indexar debes enviar `proyecto` en la solicitud; para buscar puedes indicarlo allí o en la llamada a `buscar_codigo`. Sin proyecto, las herramientas de código informan el error y no acceden a ningún workspace.

Con `null`, todos los proyectos usan subcarpetas de índice. El índice que antes estaba en la raíz para el proyecto predeterminado no se traslada automáticamente: hay que indexar ese proyecto de nuevo para utilizarlo en su nueva ubicación.

`GET /proyectos` devuelve los nombres y el predeterminado. En `POST /v1/chat/completions`, el campo opcional `proyecto` selecciona el proyecto de la conversación; en `chat.py` usa `/proyectos` para listar sin seleccionar, o `/proyecto` y `/proyecto nombre` para cambiarlo. También se aceptan `/projectos` y `/projecto`. El nombre debe figurar en el catálogo, no puede ser una ruta. La herramienta `buscar_codigo` también puede seleccionar un nombre de la lista; nunca recibe una ruta. La búsqueda no indexa proyectos automáticamente.

El CLI muestra el razonamiento recibido, el tiempo de respuesta, la espera hasta el primer contenido y, si el motor la informa, la velocidad de generación en tokens por segundo. Usa `/ayuda` para ver sus comandos y `NO_COLOR=1` para desactivar los colores.

Comandos del chat:

- `/estado`: muestra agente, proyecto, conexión, herramientas locales, mensajes y métricas de la última inferencia. El contexto solo se muestra si la API proporciona `usage` y el tamaño del contexto del agente.
- `/reintentar`: continúa el turno pendiente tras un error, corte o interrupción, sin duplicar el mensaje. Los resultados completos de herramientas **locales** ya ejecutadas se conservan; revisa sus efectos si una herramienta fue interrumpida. Las herramientas internas ejecutadas en la API podrían repetirse tras un fallo, porque sus resultados no se guardan en el historial del CLI. Mientras exista un turno pendiente, usa `/reintentar`, `/guardar` o `/nuevo` antes de enviar otro mensaje.
- `/multiline`: acepta varias líneas conservando espacios; `/fin` en una línea envía y `/cancelar` o `Ctrl+C` cancela. Las demás líneas no se interpretan como comandos.
- `/imagen "C:\ruta con espacios\foto.png"`: adjunta una imagen PNG, JPEG o WebP de hasta 8 MiB y solicita una pregunta; `/cancelar` o `Ctrl+C` cancela antes del envío. La imagen se envía al servidor configurado en `SERVIDOR_URL`. El CLI consulta la configuración del agente, pero no puede garantizar que el modelo, proyector y motor sean compatibles. Para PDF escaneados, convierte primero la página a imagen; esto no añade OCR a la lectura de PDF.
- `/guardar nombre` y `/cargar nombre`: guardan manualmente y recuperan una conversación JSON en `~/.servidor-agente-local/conversaciones`. El nombre solo admite letras ASCII, números, guiones y guion bajo. Antes de reemplazar un archivo o una sesión se pide confirmación; al cargar se comprueban el agente, el proyecto, los mensajes y las cadenas de herramientas. El proyecto predeterminado se guarda con su nombre.
- `/pensamiento on` y `/pensamiento off`: muestran u ocultan el razonamiento en la terminal, sin cambiar la generación ni las llamadas a herramientas.
- `/nuevo`, `/agente` y `/proyecto` inician una conversación limpia; `/proyectos` lista proyectos, `/ayuda` muestra la ayuda y `/salir` cierra. También se aceptan `/projecto` y `/projectos`.

El guardado incluye el historial vigente, sus resúmenes compactados, el agente, el proyecto, las fechas y el estado pendiente; no se guarda automáticamente ni se incluyen las cabeceras de autenticación o el entorno del proceso. Las imágenes se guardan en base64 sin cifrar, previa confirmación, y pueden hacer que el archivo supere el límite de 16 MiB. Se rechazan patrones habituales de secretos y variables de entorno, pero **la detección no es infalible**, tampoco inspecciona el contenido de imágenes: revisa la conversación antes de guardarla y no incluyas credenciales ni datos sensibles. Los archivos JSON son locales y no están cifrados.

El CLI informa el inicio, el resultado resumido y el tiempo de las herramientas locales y de las herramientas internas notificadas por la API, sin mostrar sus argumentos ni resultados completos. Para las internas solicita el campo opcional `seguimiento_herramientas: true` en streaming; la API emite eventos SSE `seguimiento_herramienta`. Los demás clientes no reciben estos eventos salvo que los soliciten.

Con una API local y un proyecto configurado, el chat puede usar `listar_archivos`, `buscar_texto` y `leer_archivo` sin indexar. Solo los agentes con `editar_archivos: true` pueden proponer `editar_archivo`; los desarrolladores incluidos lo tienen habilitado. Cada edición muestra un diff y requiere confirmación. Las skills de lectura bloquean la edición.

Para explorar código, el perfil de desarrollo orienta al modelo a buscar símbolos exactos con `buscar_texto` o localizar temas con `buscar_codigo`, confirmar los fragmentos en el archivo actual con `leer_archivo` y seguir llamadas e imports. Las herramientas de archivos del chat operan sobre el proyecto activo: selecciona con `/proyecto` el mismo proyecto que consultas en el índice. La disponibilidad depende del cliente y de las skills; si falta una herramienta o el índice, el modelo debe indicar la limitación. Son instrucciones, no una garantía de que el modelo ejecute cada paso.

`leer_archivo` lee texto UTF-8 o extrae texto de un PDF por página; si no se indican líneas o página empieza por el principio. En un PDF, las líneas solicitadas corresponden a la página elegida y el resultado indica la siguiente página. En páginas largas devuelve un desplazamiento para continuar con los mismos parámetros. Los PDF cifrados o mayores de 10 MiB no se admiten; las páginas escaneadas sin texto requieren OCR, que no está incluido. `buscar_texto` busca únicamente en archivos de texto, no en PDF.

Las herramientas se ejecutan en el proceso del chat, no en la API. Aceptan únicamente rutas relativas del proyecto, rechazan enlaces, puntos de unión y archivos con enlaces físicos múltiples, y excluyen `.env`, claves y algunos directorios sensibles. La búsqueda y las respuestas están acotadas. **Estas exclusiones no detectan todos los secretos**; revisa el contenido de los proyectos que habilites. Las herramientas de archivos se desactivan si la API no es local.

El campo opcional `herramientas_chat` de la solicitud habilita el protocolo para el chat, pero no identifica al cliente: otro cliente puede imitarlo. La API devuelve las llamadas al cliente y no puede controlar lo que ese cliente ejecute. Los clientes que no lo solicitan conservan su comportamiento.

Para indexar explícitamente otro proyecto, con la API de embeddings ejecutándose, usa el script MCP existente:

```powershell
$env:MCP_PROYECTO = "inventario"
.\.venv\Scripts\python.exe -c "from mcp_busqueda import indexar_proyecto; print(indexar_proyecto())"
```

El MCP usa `MCP_API_URL` y `API_KEY` para conectar con la API. Si se usan prefijos, configura `MCP_DOCUMENT_PREFIX` y `MCP_QUERY_PREFIX` iguales a los correspondientes `CODE_SEARCH_DOCUMENT_PREFIX` y `CODE_SEARCH_QUERY_PREFIX` de la API. Con el catálogo, `MCP_PROYECTO` selecciona un proyecto fijo para el proceso MCP; sin él se usa el predeterminado.

### Clientes de chat

Usa estos valores en clientes que acepten un proveedor OpenAI-compatible:

| Campo | Valor |
|---|---|
| URL base | `http://127.0.0.1:8000/v1` |
| Modelo | `desarrollador` |
| API key | La misma clave de `API_KEY`, si configuraste una |

Si un cliente pide la URL completa de completions en lugar de la URL base, usa `http://127.0.0.1:8000/v1/chat/completions`.

## Búsqueda web

El agente puede decidir si necesita buscar información externa usando la herramienta `buscar_en_web`. El flujo funciona con solicitudes normales y con streaming:

1. El modelo solicita una búsqueda.
2. El servidor consulta SearXNG.
3. Los resultados se agregan a la conversación y el modelo prepara la respuesta.

La búsqueda requiere que `SEARXNG_URL` apunte a una instancia activa y accesible. Además, la versión de llama.cpp y la plantilla de chat incluida en el modelo deben admitir tool calling. La compatibilidad puede variar entre modelos y clientes; si el modelo no invoca la herramienta, revisa sus registros y configuración.

Si administras SearXNG, verifica que `json` esté habilitado en `search.formats` junto a los formatos que necesites. Consulta la [configuración de búsqueda de SearXNG](https://docs.searxng.org/admin/settings/settings_search.html). Puedes comprobar tu instancia desde PowerShell, reemplazando la dirección por la tuya:

```powershell
Invoke-RestMethod -Uri "http://127.0.0.1:8888/search?q=python&format=json"
```

La API no instala ni inicia SearXNG. Sin una instancia accesible, el chat normal puede funcionar, pero las búsquedas que el modelo solicite fallarán.

La búsqueda está activada por defecto. Para desactivarla, configura `WEB_SEARCH_ENABLED=false` en `.env` y reinicia la API: el servidor deja de ofrecer su herramienta `buscar_en_web`. Esto no desactiva herramientas de búsqueda propias del cliente.

El servidor limita los resultados y los trata como información externa no confiable. Las llamadas comparten los controles descritos en [Skills locales](#skills-locales). En streaming, los errores posteriores al inicio de la respuesta se envían en el flujo SSE, aunque el estado HTTP sea `200`.

## Skills locales

Las skills se agrupan en `config/skills/`; `SKILLS_DIR` permite cambiar esa raíz. Cada agente elige un grupo en su YAML:

```yaml
skills: desarrollo  # desarrollo, trabajo o []
```

Si falta `skills`, el agente no carga ninguna. La estructura es:

```text
config/skills/
  desarrollo/_base.md
  desarrollo/revisar-codigo/SKILL.md
  trabajo/_base.md
  trabajo/resumir/SKILL.md
```

Cada `SKILL.md` tiene frontmatter obligatorio y un cuerpo en UTF-8:

```markdown
---
name: revisar-codigo
description: Revisa código y busca errores.
triggers: ["revis", "code review"]
prioridad: 2
modo: lectura
herramientas: [buscar_codigo]
herramientas_chat: [listar_archivos, buscar_texto, leer_archivo]
requiere: []
---
## Pasos
- Examina los cambios.
## Formato de salida
Archivo — problema — corrección.
## Límites
- No edites archivos.
```

`name` debe coincidir con la carpeta y contener minúsculas, números y guiones. Los triggers son prefijos al inicio de palabra, sin distinguir mayúsculas ni acentos. El servidor cuenta los triggers coincidentes, desempata por `prioridad` descendente y nombre, y carga como máximo dos skills. Inyecta `_base.md` una sola vez cuando hay al menos una skill activa. Utiliza el último mensaje real del usuario, ignorando resultados de herramientas y contexto del cliente.

`modo` es `lectura` o `escritura`. `herramientas` es la lista blanca y `[]` no permite ninguna. `requiere` debe ser un subconjunto de esa lista: si una herramienta requerida no está habilitada, la skill no se selecciona. Se reconocen los nombres `buscar_en_web`, `buscar_codigo`, `indexar_proyecto` y `leer_lineas`; actualmente las herramientas controladas directamente por la API son las tres primeras. `leer_lineas` pertenece al MCP separado, no a la API.

`herramientas_chat` es una lista opcional e independiente para las herramientas locales del chat. Si falta, la skill no permite ninguna de ellas. Una skill de lectura no puede declarar `editar_archivo`.

También se pueden elegir hasta dos nombres explícitos del grupo activo con el campo adicional `skills`:

```json
{
  "model": "desarrollador",
  "messages": [{"role": "user", "content": "Revisa este código"}],
  "skills": ["revisar-codigo"]
}
```

El catálogo se guarda en caché y se recarga al cambiar sus archivos. Al arrancar y recargar se advierte sobre frontmatter inválido, herramientas desconocidas y triggers duplicados; las skills inválidas se omiten. El log de cada solicitud indica las skills activas y sus puntajes. Instala solo instrucciones de confianza; no se ejecutan scripts adjuntos.

Con skills activas, la API ofrece únicamente la unión de sus listas blancas. Si alguna es de lectura, prevalece la lectura y se bloquea también `indexar_proyecto` de forma conservadora; una auditoría o revisión de interfaz activa lectura para `diseno-frontend`. Si `tool_choice` obliga a usar una herramienta excluida, la solicitud devuelve HTTP 400. La API no puede comprobar los efectos de funciones arbitrarias del cliente y normalmente no las ofrece con restricciones activas. La excepción explícita `herramientas_chat` devuelve al cliente únicamente las herramientas declaradas para el chat; su ejecución y garantías dependen de ese cliente.

Por defecto, el límite es de 12 llamadas: al llegar a él el modelo recibe un aviso y debe responder sin más herramientas. La segunda llamada idéntica recibe un aviso; la tercera corta el uso de herramientas. La API cuenta las llamadas de la solicitud actual y las incluidas en el historial del turno. El cliente debe reenviar las llamadas del asistente para contabilizarlas en solicitudes posteriores. Las vueltas internas anteriores no siempre aparecen en el historial del cliente, por lo que el contador puede reiniciarse parcialmente entre solicitudes. La API tampoco puede controlar herramientas ejecutadas fuera de ella. Se pueden configurar en `.env` y requieren reinicio:

```dotenv
SKILLS_TOOL_FILTER_ENABLED=true
SKILLS_READ_ONLY_ENABLED=true
TOOL_CALL_LIMIT_ENABLED=true
TOOL_REPEAT_DETECTION_ENABLED=true
MAX_TOOL_CALLS=12
```

## Contexto y consumo

`GET /v1/models` publica el contexto por slot (`ctx_size / parallel`) y el límite de salida del agente. Si tu cliente no los detecta, configúralos manualmente.

La API puede avisar al alcanzar el 80 % y el 95 % del contexto. Las métricas `usage` corresponden a la **última inferencia**, no a la suma de todas las llamadas a herramientas. En streaming, solicita `"stream_options": {"include_usage": true}` para recibirlas cuando estén disponibles.

El CLI solicita compactación automática. Al alcanzar aproximadamente el 75 % del contexto por slot, o antes si no cabe la salida solicitada, la API resume los turnos antiguos con el modelo del agente, sin herramientas. Conserva las instrucciones de sistema y los dos turnos de usuario más recientes, incluidas sus cadenas de herramientas y adjuntos. El CLI guarda el historial compactado en memoria y lo envía en el siguiente turno; `/nuevo`, `/agente` y `/proyecto` siguen limpiando la conversación. No se guarda en disco ni se comparte entre sesiones. El resumen puede perder matices o contener errores: revisa los datos importantes.

Esta función es opcional para otros clientes OpenAI: envía `"compactar_contexto": true` con `n=1`. Sin ese campo, el comportamiento y la respuesta no cambian. Si hubo compactación, la respuesta normal incluye `contexto_compactado.messages`; en streaming llega un evento SSE `{"contexto_compactado":{"messages":[...]}}`. El cliente debe adoptar el último historial recibido **solo tras completar correctamente la respuesta**, agregar la respuesta o llamadas y resultados de herramientas correspondientes, y reenviarlo en el turno siguiente. Si no lo adopta, la compactación no persiste.

Los adjuntos se conservan y se estiman en 2048 tokens por imagen; esa estimación puede diferir del consumo real del modelo. Una imagen antigua puede impedir compactar el historial y agotar el contexto; usa `/nuevo` si ya no es necesaria.

Con compactación habilitada, solo se ejecutan llamadas estructuradas `tool_calls`; los bloques textuales `<execute>` y el razonamiento no se interpretan como llamadas.

La ocupación es una estimación: se tokeniza el JSON de mensajes y herramientas con `/tokenize` del motor, se añade margen para la plantilla y se estiman 2048 tokens por adjunto; el costo multimodal real depende del modelo. Se comprueba antes de cada inferencia, incluso después de herramientas internas, y se reserva el `max_tokens` efectivo (o un octavo del contexto si no está definido). El resumen se acepta solo si termina correctamente, tiene el formato esperado y reduce el contexto dejando ese margen. No se resumen turnos antiguos con adjuntos ni historiales con cadenas de herramientas incompletas; si no hay suficiente espacio o falla la medición o el resumen, se informa el error y se conserva el historial original. La validez semántica del resumen no puede garantizarse automáticamente.

`COMPACTACION_UMBRAL` configura el porcentaje de activación (1–95, predeterminado `75`); reinicia la API para aplicarlo. Los avisos y métricas anteriores no cambian.

Si una respuesta queda cortada, revisa el log, pide una respuesta más corta o ajusta el límite de salida si el agente lo permite.

## Configura otro agente o modelo

Los agentes son archivos YAML dentro de `config/agentes/`. El campo `id` es el nombre que envía el cliente como `model`; el campo `modelo` debe coincidir con el nombre de un archivo `.gguf` dentro de `MODELS_DIR`, sin la extensión.

La [plantilla completa de agente](./config/agentes/ejemplo.yaml.example) muestra
los campos opcionales, sus valores y los ajustes del motor. No termina en `.yaml`
ni `.yml`, así que no se carga como agente. Copiala a un archivo `.yaml` nuevo
y reemplaza el ID, el modelo y las opciones según el GGUF y el uso previsto.

Consulta `GET /agents` para ver los agentes configurados y sus modelos. Los
valores de contexto, memoria y muestreo de cada YAML son puntos de partida;
ajústalos según el modelo y el hardware disponibles.

Ejemplo mínimo:

```yaml
id: mi-desarrollador
nombre: Mi agente desarrollador
descripcion: Asistente de desarrollo.

modelo: nombre-exacto-del-modelo

# Opcional: perfil compartido "desarrollo" o "trabajo".
perfil_prompt: desarrollo

# Opcional: grupo de skills; omítelo para no cargar ninguna.
skills: desarrollo

# Opcional: instrucciones adicionales solo para este agente.
system_prompt: |
  Añade aquí únicamente instrucciones propias de este agente.

parametros:
  temperature: 0.3
  top_p: 0.9
  max_tokens: 4096
  forzar: false

motor:
  ctx_size: 32768
  gpu_layers: 99
  parallel: 1
```

Puedes cambiar el `id`, las instrucciones, los parámetros y el nombre del GGUF para crear otros agentes.
Las reglas comunes y los perfiles `desarrollo` y `trabajo` se definen en
`app/servicios/prompts.py`. `perfil_prompt` selecciona uno de esos perfiles y
`system_prompt` agrega instrucciones exclusivas del agente.

`system_prompt` es opcional: aunque no aparezca en el YAML, el agente recibe un mensaje `system`
con las reglas globales y el perfil seleccionado. El servidor compone ese mensaje en este orden:
reglas globales, perfil (si está configurado), `system_prompt` (si existe) y, al final, los mensajes
`system` o `developer` enviados por el cliente. Si se omite `perfil_prompt`, se aplican las reglas
globales y las instrucciones propias (si las hay).

Las descripciones actuales de herramientas y skills se inyectan por separado, así que no hace
falta copiarlas en el prompt.

### Decodificación especulativa `ngram-mod`

`ngram-mod` es una estrategia de decodificación especulativa que busca secuencias
repetidas en el contexto; **no usa ni descarga un modelo draft**. Está desactivada
por defecto y se configura por agente en `motor`:

```yaml
motor:
  ngram_mod: true
  ngram_mod_n_match: 24
  ngram_mod_n_min: 48
  ngram_mod_n_max: 64
```

Usa `ngram_mod: false` (o quita la opción) para desactivarla. Los parámetros
`ngram_mod_n_match`, `ngram_mod_n_min` y `ngram_mod_n_max` deben ser enteros
positivos; el mínimo no puede superar el máximo. Si una
opción equivalente ya está en `motor.extra_args`, se conserva esa opción en vez
de añadir otra; `--spec-type` en `extra_args` debe incluir `ngram-mod`.

El binario debe anunciar `--spec-type` con el tipo `ngram-mod` y las opciones
`--spec-ngram-mod-n-match`, `--spec-ngram-mod-n-min` y
`--spec-ngram-mod-n-max`. Al habilitarlo, el servidor comprueba estas capacidades
al iniciar el motor y falla con un error explícito si faltan. Actualiza la
compilación de llama.cpp configurada mediante `LLAMA_SERVER_PATH` si no las
reconoce.

Para comparar, usa el mismo modelo, prompt, longitud de salida y carga del equipo:
ejecuta varias generaciones con `ngram_mod: false`, luego con `true`, y compara
los tokens/s de generación registrados por llama.cpp en `logs/llama-server.log`.
Al cambiar el YAML, el motor se reinicia al atender la siguiente solicitud. Las
pruebas unitarias verifican configuración y argumentos; no miden ni garantizan
una mejora de rendimiento, que depende del modelo y del texto generado.

### Imágenes

Para usar imágenes, el modelo y la versión de llama.cpp deben admitirlas. Si el agente requiere un proyector visual, configúralo con `--mmproj` en `motor.extra_args` y comprueba que el archivo exista.

## Endpoints disponibles

| Método | Endpoint | Función |
|---|---|---|
| GET | `/` | Comprobar que la API está activa |
| GET | `/health` | Comprobar disponibilidad de la API (no verifica que haya un modelo cargado) |
| GET | `/models` | Listar archivos GGUF disponibles |
| GET | `/agents` | Listar agentes configurados |
| GET | `/agents/{agent_id}` | Consultar la configuración de un agente |
| GET | `/v1/models` | Listar agentes y el modelo de embeddings configurado |
| POST | `/v1/embeddings` | Generar embeddings con el modelo dedicado opcional |
| POST | `/agents/{agent_id}/start` | Precargar un agente (opcional) |
| GET | `/engine/status` | Consultar el estado del motor |
| POST | `/engine/stop` | Detener el modelo activo |
| POST | `/v1/chat/completions` | Generar una respuesta; admite streaming |

Si configuraste `API_KEY`, agrega `Authorization: Bearer TU_CLAVE` a las solicitudes, excepto a `GET /` y `GET /health`.

`POST /engine/stop` espera a que terminen las respuestas activas antes de detener el motor. Mientras espera, las nuevas solicitudes de chat esperan a su vez; después pueden volver a iniciar el motor.

`INFERENCE_TIMEOUT_MINUTES` en `.env` limita los minutos de inactividad al leer respuestas del motor: `0` (valor predeterminado) significa sin límite y un entero positivo configura el límite. No limita la duración total de una respuesta que sigue recibiendo datos. Al vencer se informa un error 504; en streaming, el error se envía en el flujo SSE si la respuesta ya comenzó. Reinicia la API para aplicar cambios.

## Solución de problemas

- **La API no arranca:** confirma que instalaste las dependencias en `.venv` y que el puerto `8000` está libre.
- **No encuentra llama.cpp:** comprueba que `llama-server.exe` esté en una carpeta `llama*`, en el `PATH` o en la ruta indicada por `LLAMA_SERVER_PATH`.
- **No aparece el agente o modelo:** consulta `GET /agents` y `GET /models`. Revisa que el valor `modelo` del YAML coincida con el nombre del GGUF y que `MODELS_DIR` apunte a la carpeta correcta.
- **No funcionan los embeddings:** confirma que `EMBEDDINGS_MODEL` coincide con el nombre de un GGUF disponible y que el puerto de `EMBEDDINGS_PORT` esté libre. Revisa `logs/llama-server-embeddings.log`.
- **Error al enviar imágenes:** verifica que el agente use un modelo multimodal y tenga un proyector `--mmproj` compatible y existente en `motor.extra_args`. Revisa `logs/llama-server.log`.
- **Error 401:** configura la misma clave en `.env` y en la aplicación cliente, con el prefijo `Bearer`.
- **Error de conexión desde una extensión:** verifica que Uvicorn siga activo, que la URL use el puerto `8000` y que la extensión tenga permiso para conectarse a `127.0.0.1`.
- **Falla la búsqueda web:** comprueba que SearXNG esté en ejecución, que `SEARXNG_URL` sea accesible desde este equipo y que su búsqueda responda en JSON.
- **Error al cargar una skill:** revisa la carpeta y el mensaje en el log. Las skills inválidas se omiten; comprueba los campos, el nombre y la codificación.
- **El modelo no usa la herramienta:** confirma que el cliente envíe solicitudes a `/v1/chat/completions` y que el modelo, la plantilla de chat y la configuración del cliente admitan tool calling.
- **El primer mensaje tarda:** normalmente el modelo se está cargando. Consulta `GET /engine/status` y el archivo `logs/llama-server.log`.
- La consola presenta mensajes breves con la hora, los datos del modelo, herramientas, advertencias y métricas finales en un formato de lectura rápida. Las líneas técnicas de solicitudes HTTP omiten la dirección del cliente. `logs/llama-server.log` conserva la salida completa y los arranques anteriores, pero no se vuelca al iniciar la API.

## Rendimiento

Los parámetros del bloque `motor` permiten ajustar el uso de recursos:

- `ctx_size`: tamaño del contexto. Aumentarlo consume más memoria.
- `batch_size`: tamaño máximo lógico del lote de procesamiento del prompt, en tokens. Es opcional y debe ser un entero positivo; por ejemplo, añade `batch_size: 2048` bajo `motor`. Si se omite, se usa el valor predeterminado de llama.cpp. No es el tamaño de microbatch físico (`--ubatch-size`); aumentar el lote no garantiza mayor velocidad y puede requerir más memoria. Al cambiarlo se reinicia el motor en la siguiente solicitud.
- `ubatch_size`: tamaño máximo del microbatch físico, en tokens. Es opcional y debe ser un entero positivo; por ejemplo, `ubatch_size: 512`. Si se omite, se usa el valor predeterminado de llama.cpp. Conviene mantenerlo igual o menor que `batch_size`; un valor mayor puede consumir más memoria y no garantiza mayor velocidad. Al cambiarlo se reinicia el motor en la siguiente solicitud. No lo declares también mediante `extra_args`, para evitar argumentos duplicados.
- `gpu_layers`: cantidad máxima de capas que llama.cpp intenta ejecutar en la GPU. `99` solicita tantas como sea posible; `"auto"` deja que el binario seleccione cuántas descargar según la memoria disponible.
- `parallel`: cantidad de solicitudes que el motor puede atender en paralelo; más paralelismo puede consumir más memoria y reducir el contexto disponible por solicitud.
- `motor.extra_args` también permite opciones de servidor como `--cont-batching`, `--slot-save-path ./slots`, `--timeout 600` y `--no-webui`, si la versión de llama.cpp las admite. Las rutas relativas de `--slot-save-path` y `--mmproj` se resuelven desde la raíz del proyecto. El guardado de slots añade E/S a disco y `--timeout` limita la inactividad de lectura/escritura del servidor; no sustituye al timeout de inferencia del cliente.

Cambia un valor por vez y compara el resultado. No hay una configuración óptima universal: depende del modelo, su cuantización y el hardware.

## Seguridad y alcance

Por defecto, la API solo escucha en `127.0.0.1`, es decir, en el propio equipo. No la expongas directamente a Internet. Si configuras `API_KEY`, usa una clave privada y evita compartir el archivo `.env`.

El proyecto está en desarrollo. Su compatibilidad OpenAI se limita a los endpoints descritos en esta guía.
