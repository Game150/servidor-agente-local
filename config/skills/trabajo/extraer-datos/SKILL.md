---
name: extraer-datos
description: Extrae campos de texto y los presenta en tabla o JSON.
triggers: ["extrae datos", "extraer datos", "extrae los datos", "convierte a json", "extrae campos"]
prioridad: 2
modo: lectura
herramientas: []
herramientas_chat: [listar_archivos, buscar_texto, leer_archivo]
requiere: []
---
## Pasos
- Identifica el texto fuente y los campos pedidos.
- Extrae únicamente los valores presentes.
- Conserva las unidades y el contexto necesario.
- Presenta una tabla o JSON válido según se solicite.

## Formato de salida
`{"nombre": "[dato]", "fecha": "[dato]"}`.

## Límites
- No rellenes campos ausentes con valores inventados.
