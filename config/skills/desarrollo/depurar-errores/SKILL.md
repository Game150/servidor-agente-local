---
name: depurar-errores
description: Investiga y corrige fallos reproducibles.
triggers: ["depur", "corrige el error", "corrige el bug", "fallo", "no funciona", "traceback"]
prioridad: 2
modo: escritura
herramientas: [buscar_codigo]
herramientas_chat: [listar_archivos, buscar_texto, leer_archivo, editar_archivo]
requiere: []
---
## Pasos
- Reproduce el fallo con los datos disponibles.
- Localiza el punto de fallo y plantea una hipótesis.
- Aplica el cambio mínimo que ataque la causa.
- Repite la reproducción y ejecuta la prueba pertinente.
- Detente tras dos intentos fallidos y explica el bloqueo.

## Formato de salida
`Causa: ...; cambio: ...; verificación: ...`.

## Límites
- No afirmes que reprodujiste o corregiste el fallo si no pudiste comprobarlo.
