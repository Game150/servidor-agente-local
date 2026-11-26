---
name: mensajes-commit
description: Propone un mensaje de commit convencional a partir del diff.
triggers: ["commit", "mensaje de confirmacion", "mensaje de cambios"]
prioridad: 2
modo: lectura
herramientas: [buscar_codigo]
requiere: []
---
## Pasos
- Consulta el estado y el diff de Git cuando estén disponibles.
- Identifica el cambio principal y su intención.
- Elige un tipo convencional adecuado.
- Escribe un asunto breve y agrega cuerpo solo si aporta contexto.

## Formato de salida
`fix(api): valida el límite de llamadas`

## Límites
- No crees el commit ni atribuyas cambios que no hayas visto.
