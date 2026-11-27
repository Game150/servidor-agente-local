---
name: revisar-codigo
description: Revisa cambios o código y comunica defectos verificables.
triggers: ["revis", "code review", "diff", "audita el codigo"]
prioridad: 2
modo: lectura
herramientas: [buscar_codigo]
herramientas_chat: [listar_archivos, buscar_texto, leer_archivo]
requiere: []
---
## Pasos
- Comprueba el estado y el diff de Git cuando estén disponibles.
- Lee los cambios y sus llamadas relevantes.
- Busca errores de comportamiento y riesgos demostrables.
- Ordena los hallazgos por gravedad y sugiere una corrección.

## Formato de salida
`Gravedad — archivo: símbolo — problema — corrección sugerida`.

## Límites
- No edites archivos durante la revisión.
- Si no puedes consultar el diff, indícalo.
