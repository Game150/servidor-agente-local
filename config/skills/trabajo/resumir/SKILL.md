---
name: resumir
description: Resume un texto manteniendo sus ideas principales.
triggers: ["resum", "sintetiza", "sintesis"]
prioridad: 1
modo: lectura
herramientas: []
herramientas_chat: [listar_archivos, buscar_texto, leer_archivo]
requiere: []
---
## Pasos
- Identifica el propósito y las ideas principales del texto.
- Elimina repeticiones y detalles secundarios.
- Conserva condiciones, cifras y matices importantes.
- Ajusta la extensión a lo solicitado.

## Formato de salida
`Idea principal: ...` seguida de tres puntos clave.

## Límites
- No añadas conclusiones ajenas al texto.
