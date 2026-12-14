# Preguntas de práctica

> Copia literal de `docs/estudio-observabilidad.md` l.329-346. No parafrasear; si el documento cambia, volver a copiar (ver `observability-study`, sección actualizar documento).

### Preguntas de práctica

Responde primero sin mirar; después revisa.

| # | Pregunta | Respuesta corta |
| --- | --- | --- |
| 1 | ¿Cuál es la diferencia entre monitorear y observar? | Monitorear vigila umbrales conocidos; observar permite hacer preguntas nuevas con los datos que el sistema ya genera |
| 2 | ¿Qué pregunta responde cada señal? | Métricas: qué. Trazas: dónde. Logs: por qué |
| 3 | ¿Por qué un contenedor arranca más rápido que una VM? | Comparte el sistema operativo del host en vez de traer uno completo |
| 4 | ¿Qué problema resuelve Kubernetes y qué problema nuevo crea? | Automatiza reparación, escalado, ubicación y actualizaciones; hace la infraestructura dinámica y difícil de vigilar a mano |
| 5 | El checkout sube de 400 ms a 2.1 s. ¿Qué recorrido sigues en Dynatrace? | Alerta, Service flow, PurePath y causa raíz (por ejemplo, una consulta SQL sin índice) |
| 6 | Escribe en DQL: errores por Pod en el namespace payments | `fetch logs \| filter k8s.namespace.name == "payments" \| filter loglevel == "ERROR" \| summarize errores = count(), by:{k8s.pod.name} \| sort errores desc` |
| 7 | ¿Qué es el p99 y por qué importa más que el promedio? | El tiempo bajo el cual está el 99% de las peticiones; muestra a los usuarios que peor lo pasan, que el promedio esconde |
| 8 | Un endpoint da 500. ¿Qué miras primero y por qué? | La excepción en Application Insights (Failures/Exceptions): el 500 es el síntoma y la excepción es la pista |
| 9 | Postman devuelve 200 pero el navegador no muestra datos. ¿Qué sospechas? | CORS: el backend responde y el navegador bloquea; se confirma en Console y se corrige permitiendo el origen exacto en el backend |
| 10 | La lista sale vacía y el backend no registra requests. ¿Qué significa? | El problema ocurre antes de llegar al backend, probablemente una URL mal configurada; hay que reconstruir y redesplegar el frontend |
| 11 | Después de un fix, la validación falla. ¿A qué paso vuelves? | A Observar, no a Corregir |
| 12 | ¿Por qué "responde" no significa "está listo"? | /health solo dice que el proceso vive; /health/deep verifica configuración y dependencias; /api/status confirma la release |

