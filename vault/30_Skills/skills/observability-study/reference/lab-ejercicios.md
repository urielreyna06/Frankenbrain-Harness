# Ejercicios guiados para el Dynatrace Playground

Cada ejercicio parte de un caso del documento de estudio. La respuesta esperada es la que el documento da.
Navegación exacta de la interfaz del Playground: pendiente de verificar (no se descargó documentación de la interfaz).

| # | Objetivo | Pasos | Criterio de éxito (según el documento) |
| --- | --- | --- | --- |
| 1 | Leer un servicio | Abrir un servicio y localizar tiempo de respuesta (p50/p90/p99), tasa de fallos, throughput y saturación | Nombrar las 4 señales y decir cuál indica lentitud |
| 2 | Checkout lento | Seguir alerta -> Service flow -> PurePath -> causa raíz | Llegar a la dependencia lenta y nombrar la causa (ejemplo del documento: consulta SQL sin índice) |
| 3 | DQL básico | Escribir `fetch` + `filter` + `summarize` + `sort` sobre logs | Errores por Pod con el Pod con más errores primero (ver `reference/preguntas-practica.md` pregunta 6) |
| 4 | Kubernetes | Pasar de nodo a Pods a servicio a traza a log | Nombrar el Pod con más errores y a qué servicio pertenece |
| 5 | Mapa | Abrir Smartscape | Explicar qué conecta (hosts, contenedores, procesos, servicios) |

Registrar el resultado de cada ejercicio con hora en `observability-temas-debiles.md` si se falla.
