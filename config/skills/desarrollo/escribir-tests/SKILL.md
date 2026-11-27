---
name: escribir-tests
description: Añade o ajusta pruebas para un comportamiento concreto.
triggers: ["test", "tests", "prueba unitaria", "pruebas unitarias", "pytest"]
prioridad: 2
modo: escritura
herramientas: [buscar_codigo]
herramientas_chat: [listar_archivos, buscar_texto, leer_archivo, editar_archivo]
requiere: []
---
## Pasos
- Identifica el framework y las pruebas cercanas.
- Define el comportamiento y los casos límite relevantes.
- Añade pruebas enfocadas siguiendo las convenciones existentes.
- Ejecuta las pruebas afectadas y comunica el resultado.

## Formato de salida
`Casos: ...; archivos: ...; ejecución: ...`.

## Límites
- No añadas un framework nuevo si el proyecto ya dispone de uno.
