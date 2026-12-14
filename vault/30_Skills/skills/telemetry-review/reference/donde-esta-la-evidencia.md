# Dónde está la evidencia, capa por capa

> Copia literal de `docs/estudio-observabilidad.md` l.235-243. No parafrasear; si el documento cambia, volver a copiar (ver `observability-study`, sección actualizar documento).

**Dónde está la evidencia, capa por capa.** Empieza donde está el síntoma y baja hasta el primer punto donde la realidad no coincide con lo esperado. La ausencia de evidencia también es evidencia: si el backend no registra ningún request, el problema ocurre antes de llegar a él.

| Capa | Qué mirar |
| --- | --- |
| Navegador | DevTools → Console y Network: URL llamada, código HTTP, errores CORS |
| HTTP | `curl -i` o Postman: código, headers y cuerpo de la respuesta |
| Aplicación | Application Insights: requests, exceptions, traces, dependencies |
| Plataforma | App Service: Log stream, App settings, CORS, Diagnose and solve problems |
| Código e IaC | Repositorio: archivos de configuración, `main.tf`, `git diff` |

