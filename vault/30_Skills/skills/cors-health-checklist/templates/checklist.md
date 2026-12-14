# Checklist CORS y salud: <entorno>

Hora: <HH:MM>   Origen del navegador: <https://... sin "/" final>   Objetivo: <URL de la API>
Aviso previo al operador si el objetivo es producción: <sí / no aplica>

Cada ítem lleva comando de solo lectura, resultado y evidencia citada (enmascarada).

| # | Ítem | Comando o fuente | Resultado | Evidencia y confianza |
| --- | --- | --- | --- | --- |
| 1 | La API responde sin Origin | `curl -i <URL>` | | |
| 2 | La respuesta con Origin trae `Access-Control-Allow-Origin` igual al origen exacto | `curl -i <URL> -H "Origin: <ORIGEN>"` | | |
| 3 | El preflight OPTIONS responde con el origen permitido | `curl -i -X OPTIONS <URL> -H "Origin: <ORIGEN>" -H "Access-Control-Request-Method: GET"` | | |
| 4 | No hay `*` junto con credenciales | cabeceras de 2 y 3 | | |
| 5 | CORS no está definido a la vez en la plataforma y en el código | App Service CORS vs configuración del backend (lectura) | | |
| 6 | Origen permitido coincide con la URL real del frontend (https, sin "/" final) | configuración del backend | | |
| 7 | `/health` (liveness) | `curl -i <URL>/health` | | |
| 8 | `/health/deep` (readiness) | `curl -i <URL>/health/deep` | | |
| 9 | `/api/status` (release lista, feature flags) | `curl -i <URL>/api/status` | | |
| 10 | Validado en el navegador, no solo en Postman | DevTools · Console y Network | | |

Los comandos `curl` son comandos HTTP estándar escritos por la skill; no vienen del documento de estudio.
Un ítem sin evidencia se marca "sin evidencia", no "ok".
