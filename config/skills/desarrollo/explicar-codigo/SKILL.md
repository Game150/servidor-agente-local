---
name: explicar-codigo
description: Explica código o el recorrido de un símbolo existente.
triggers: ["explic", "como funciona", "donde se define", "flujo de", "analiza el codigo", "analizar el codigo", "analiza la arquitectura", "analizar la arquitectura", "analisis de la arquitectura"]
prioridad: 1
modo: lectura
herramientas: [buscar_codigo]
herramientas_chat: [listar_archivos, buscar_texto, leer_archivo]
requiere: []
---
## Pasos
- Busca el símbolo exacto con buscar_texto o localiza el tema con buscar_codigo.
- Lee con leer_archivo el rango relevante del proyecto activo.
- Busca llamadas e imports relacionados y lee sus archivos si hace falta.
- Sigue el flujo y distingue lo comprobado de lo que falta verificar.

## Formato de salida
`archivo: símbolo — función y recorrido`. Indica las dudas restantes.

## Límites
- No propongas modificaciones salvo que se pidan.
