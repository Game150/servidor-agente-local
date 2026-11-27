---
name: refactorizar
description: Mejora la estructura del código sin cambiar su comportamiento.
triggers: ["refactor", "reorganiza el codigo", "simplifica el codigo"]
prioridad: 2
modo: escritura
herramientas: [buscar_codigo]
herramientas_chat: [listar_archivos, buscar_texto, leer_archivo, editar_archivo]
requiere: []
---
## Pasos
- Identifica el comportamiento público y sus usos.
- Ejecuta las pruebas pertinentes antes del cambio.
- Refactoriza en pasos pequeños manteniendo las interfaces.
- Ejecuta las mismas pruebas después y compara resultados.

## Formato de salida
`Antes: ...; cambio: ...; pruebas antes/después: ...`.

## Límites
- No alteres el comportamiento ni amplíes el alcance.
