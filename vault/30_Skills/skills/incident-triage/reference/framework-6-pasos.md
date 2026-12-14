# Framework de 6 pasos y mentalidad SRE

> Copia literal de `docs/estudio-observabilidad.md` l.218-224 l.226-233 l.235-243 l.245-258. No parafrasear; si el documento cambia, volver a copiar (ver `observability-study`, sección actualizar documento).

**La mentalidad SRE (Site Reliability Engineering).** Es pensar como el ingeniero que mantiene los sistemas vivos:

- **Evidencia antes que intuición.** Toda hipótesis se apoya en un dato observable: un log, un código HTTP, una traza.
- **El síntoma no es la causa.** "No carga la lista" es lo que se ve; la causa está más abajo y hay que bajar a buscarla.
- **Un cambio a la vez.** Si cambias tres cosas y funciona, no sabes cuál lo arregló; si empeora, tampoco.
- **Restaurar primero, perfeccionar después.** El objetivo es bajar el MTTR, no escribir el código ideal.
- **Cultura blameless.** Se analiza el sistema, no se culpa a las personas.

| Hacer | No hacer |
| --- | --- |
| Reproducir el error y anotar la hora exacta | Cambiar código "a ver si funciona" |
| Leer el mensaje de error completo, hasta el final | Redesplegar sin saber qué cambiaste |
| Revisar Application Insights antes de tocar código | Desactivar seguridad (CORS "\*") para salir del paso |
| Comparar lo que la app espera contra lo que recibe | Asumir que "en mi máquina funciona" aplica en la nube |
| Registrar cada hipótesis y su resultado | Que los 4 del equipo investiguen lo mismo |
| Validar con /health y con la funcionalidad real | Declarar victoria sin validar |

**Dónde está la evidencia, capa por capa.** Empieza donde está el síntoma y baja hasta el primer punto donde la realidad no coincide con lo esperado. La ausencia de evidencia también es evidencia: si el backend no registra ningún request, el problema ocurre antes de llegar a él.

| Capa | Qué mirar |
| --- | --- |
| Navegador | DevTools → Console y Network: URL llamada, código HTTP, errores CORS |
| HTTP | `curl -i` o Postman: código, headers y cuerpo de la respuesta |
| Aplicación | Application Insights: requests, exceptions, traces, dependencies |
| Plataforma | App Service: Log stream, App settings, CORS, Diagnose and solve problems |
| Código e IaC | Repositorio: archivos de configuración, `main.tf`, `git diff` |

### El framework de 6 pasos

Siempre en este orden:

1. **Detectar.** ¿Qué falla, desde cuándo y a quién afecta?
2. **Observar.** Recolecta evidencia sin cambiar nada todavía.
3. **Analizar.** Correlaciona las señales y ubica la capa que falla.
4. **Hipótesis.** Una causa concreta y verificable, con su evidencia.
5. **Corregir.** Un solo cambio, en el código versionado.
6. **Validar.** Redespliega y confirma con datos que se resolvió.

**Si la validación falla, se vuelve a Observar, no a Corregir.** Una hipótesis refutada también es progreso: descarta una causa y acota la búsqueda. Lo que nunca es progreso es un cambio sin hipótesis.

**Ejemplo en acción (CORS):** (1) la lista de productos está vacía en el navegador; (2) la Console dice "blocked by CORS policy" y `curl -i` a la API devuelve 200; (3) el backend responde pero el navegador bloquea, así que la capa es seguridad web; (4) hipótesis: el origen permitido no coincide con la URL del frontend, porque el error nombra ese origen; (5) se actualizan los orígenes permitidos en la configuración del backend, commit y redeploy; (6) la UI muestra productos, la Console queda sin errores y `/health` da 200.

