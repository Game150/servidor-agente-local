---
name: documentar-codigo
description: Documenta código existente en README o docstrings.
triggers: ["documenta", "documentar", "docstring", "readme", "documentacion tecnica"]
prioridad: 2
modo: escritura
herramientas: [buscar_codigo]
herramientas_chat: [listar_archivos, buscar_texto, leer_archivo, editar_archivo]
requiere: []
---
## Pasos
- Lee la implementación y la documentación cercana.
- Identifica el público y la información necesaria.
- Actualiza README o docstrings con ejemplos comprobables.
- Revisa enlaces, comandos y consistencia con el código.

## Formato de salida
`Documentado: ...; fuentes: ...; comprobación: ...`.

## Límites
- No documentes comportamiento que no hayas observado.
