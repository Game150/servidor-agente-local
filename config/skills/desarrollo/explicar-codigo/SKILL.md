---
name: explicar-codigo
description: Explica código o el recorrido de un símbolo existente.
triggers: ["explic", "como funciona", "donde se define", "flujo de"]
prioridad: 1
modo: lectura
herramientas: [buscar_codigo]
herramientas_chat: [listar_archivos, buscar_texto, leer_archivo]
requiere: []
---
## Pasos
- Busca primero el símbolo exacto.
- Amplía la búsqueda a sus llamadas y dependencias si hace falta.
- Lee el contexto pertinente y sigue el flujo.
- Distingue lo comprobado de lo que falta verificar.

## Formato de salida
`archivo: símbolo — función y recorrido`. Indica las dudas restantes.

## Límites
- No propongas modificaciones salvo que se pidan.
