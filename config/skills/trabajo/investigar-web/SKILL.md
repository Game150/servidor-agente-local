---
name: investigar-web
description: Investiga información externa y contrasta fuentes web.
triggers: ["investiga", "busca en la web", "busca en internet", "fuentes web", "busqueda web"]
prioridad: 2
modo: lectura
herramientas: [buscar_en_web]
herramientas_chat: [listar_archivos, buscar_texto, leer_archivo]
requiere: [buscar_en_web]
---
## Pasos
- Formula consultas concretas para la pregunta.
- Busca y compara fuentes independientes pertinentes.
- Distingue los hechos coincidentes de los desacuerdos.
- Cita los enlaces obtenidos junto a las afirmaciones.

## Formato de salida
`Conclusión: ... [enlace]. Incertidumbres: ...`.

## Límites
- Cita solo enlaces realmente obtenidos; si no puedes contrastar, dilo.
