# CORS y niveles de health check

> Copia literal de `docs/estudio-observabilidad.md` l.185-185 l.276-278. No parafrasear; si el documento cambia, volver a copiar (ver `observability-study`, sección actualizar documento).

- **CORS (Cross-Origin Resource Sharing).** El portero del navegador: decide qué sitios pueden pedir datos a otro. Un origen es protocolo + dominio + puerto, así que `https://miapp.com` y `https://api.miapp.com` son distintos aunque sean de la misma empresa. Si no está permitido, el navegador bloquea la respuesta.

- **CORS.** El navegador envía primero una pregunta OPTIONS (preflight) para saber si el origen está permitido; si el backend responde sin `Access-Control-Allow-Origin` para ese origen, el navegador descarta la respuesta. Se corrige en el backend, permitiendo el origen exacto del frontend (https, sin "/" final). Nunca uses "\*" con credenciales, no mezcles el CORS del App Service con el del código (el de la plataforma toma el control) y valida en el navegador, no en Postman.

**"Responde" no significa "está listo".** Tres niveles de revisión: `/health` (liveness: ¿el proceso está vivo?), `/health/deep` (readiness: ¿la configuración y las dependencias están listas para producción?) y `/api/status` (validación final: ¿el negocio declara la release lista, con feature flags?). Arreglar un error puede revelar el siguiente, porque los errores de arriba enmascaran a los de abajo; después de cada fix, redespliega y vuelve a observar.

