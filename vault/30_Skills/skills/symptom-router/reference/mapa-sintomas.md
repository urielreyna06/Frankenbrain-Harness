# Mapa de síntomas, lectura de stack trace y trampas

> Copia literal de `docs/estudio-observabilidad.md` l.260-278. No parafrasear; si el documento cambia, volver a copiar (ver `observability-study`, sección actualizar documento).

### Mapa de síntomas: del síntoma a la primera evidencia

| Caso | Síntoma visible | Primera evidencia | Dónde mirar |
| --- | --- | --- | --- |
| API responde 500 | El endpoint devuelve un error genérico | Excepción con tipo, mensaje y stack | App Insights · Failures y exceptions |
| Variable de entorno | La app arranca pero un servicio no se inicializa | "Required setting '...' not found" | exceptions, App settings y `main.tf` |
| URL mal configurada | El frontend carga con datos vacíos | Network: host inexistente o error de DNS; el backend no recibe requests | DevTools · Network |
| Error de integración | 404, 415 o datos mal mapeados | Ruta o campo JSON distinto al contrato | Network y requests (resultCode) |
| CORS | Postman funciona, el navegador no | "blocked by CORS policy" en Console | DevTools · Console y requests OPTIONS |

**Cómo leer un stack trace**, en cuatro pasos: el **tipo** (qué clase de error es), el **mensaje** (casi siempre nombra lo que falta), la **primera línea propia** (el primer archivo de tu código, donde empieza la búsqueda) y el **contexto** (qué necesita ese código para funcionar: configuración, dependencia o dato). El 500 es el síntoma; la excepción es la pista.

**Trampas típicas por caso:**

- **URL mal configurada.** En apps web la URL se incrusta al compilar, así que cambiar un App Setting no basta: hay que editar, reconstruir y redesplegar el frontend.
- **Integración.** Ambos lados funcionan pero no se entienden: ruta (`/api/product` contra `/api/products`, 404), verbo (POST donde se espera GET, 405), Content-Type (texto donde se espera JSON, 415 o 400), campo JSON (`productName` contra `name`, 200 con datos vacíos) o protocolo (HTTPS llamando a HTTP, bloqueado). El contrato (OpenAPI) es el juez: el primer campo que no coincide es la causa raíz. Un 200 con datos vacíos también es un error.
- **CORS.** El navegador envía primero una pregunta OPTIONS (preflight) para saber si el origen está permitido; si el backend responde sin `Access-Control-Allow-Origin` para ese origen, el navegador descarta la respuesta. Se corrige en el backend, permitiendo el origen exacto del frontend (https, sin "/" final). Nunca uses "\*" con credenciales, no mezcles el CORS del App Service con el del código (el de la plataforma toma el control) y valida en el navegador, no en Postman.

**"Responde" no significa "está listo".** Tres niveles de revisión: `/health` (liveness: ¿el proceso está vivo?), `/health/deep` (readiness: ¿la configuración y las dependencias están listas para producción?) y `/api/status` (validación final: ¿el negocio declara la release lista, con feature flags?). Arreglar un error puede revelar el siguiente, porque los errores de arriba enmascaran a los de abajo; después de cada fix, redespliega y vuelve a observar.

