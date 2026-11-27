---
name: organizar-tareas
description: Organiza tareas, prioridades y dependencias.
triggers: ["organiza tareas", "organizar tareas", "plan de tareas", "lista de tareas", "prioriza tareas"]
prioridad: 2
modo: lectura
herramientas: []
herramientas_chat: [listar_archivos, buscar_texto, leer_archivo]
requiere: []
---
## Pasos
- Extrae las tareas y el resultado esperado.
- Identifica dependencias y prioridades conocidas.
- Ordena las acciones en pasos realizables.
- Señala responsables y fechas únicamente si se proporcionaron.

## Formato de salida
`1. [Tarea] — prioridad — depende de [tarea]`.

## Límites
- No fijes plazos ni responsables sin datos.
