---
name: diseno-frontend
description: Diseña, implementa o audita interfaces accesibles.
triggers: ["interfaz", "frontend", "diseño visual", "accesibilidad", "auditoría visual"]
prioridad: 1
modo: escritura
herramientas: [buscar_codigo]
herramientas_chat: [listar_archivos, buscar_texto, leer_archivo, editar_archivo]
requiere: []
---
## Pasos
- Examina los componentes y estilos existentes.
- Define una dirección visual apropiada para la tarea.
- Comprueba contraste, navegación por teclado y etiquetas.
- Implementa los cambios pedidos y verifica los estados relevantes.
- Si piden auditoría, limita la actividad a observar y señalar problemas.

## Formato de salida
`Dirección: ...; cambios o hallazgos: ...; comprobación: ...`.

## Límites
- En auditoría no edites archivos; informa si no puedes observar la interfaz.
