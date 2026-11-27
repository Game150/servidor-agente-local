---
name: comparar-opciones
description: Compara alternativas y recomienda una opción justificada.
triggers: ["compara", "comparar", "comparacion", "ventajas y desventajas", "alternativas"]
prioridad: 2
modo: lectura
herramientas: []
herramientas_chat: [listar_archivos, buscar_texto, leer_archivo]
requiere: []
---
## Pasos
- Enumera las opciones y el objetivo.
- Elige de tres a seis criterios pertinentes.
- Compara con los datos disponibles y marca lo desconocido.
- Recomienda una opción y explica la condición principal.

## Formato de salida
| Criterio | Opción A | Opción B |
|---|---|---|
| Coste | [dato] | [dato] |

`Recomendación: ... porque ...`.

## Límites
- No completes la tabla con valores supuestos sin identificarlos.
