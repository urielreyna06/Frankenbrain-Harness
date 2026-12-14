# Veredicto de release: <servicio> <versión o commit> en <entorno>

Hora de despliegue: <HH:MM>   Hora de esta validación: <HH:MM>   Producción: <sí / no> (avisado: <sí / no aplica>)

## Antes del despliegue (si se revisó)
| Revisión | Resultado | Evidencia |
| --- | --- | --- |
| Recursos destruidos o recreados en el plan | | |
| Cambios de configuración que afectan a la app | | |
| Un solo cambio por despliegue | | |
| Plan de reversión escrito | | |

## Después del despliegue
| Prueba | Resultado | Evidencia y confianza |
| --- | --- | --- |
| `/health` (liveness) | | |
| `/health/deep` (readiness) | | |
| `/api/status` (release lista) | | |
| Prueba de humo del flujo crítico | | |
| Tasa de errores en los primeros minutos frente a la línea base | | |
| Latencia en los primeros minutos frente a la línea base | | |

La línea base y los umbrales: "a definir por el equipo" si no están en `observability-context.md`.

## Veredicto
**SEGUIR** o **REVERTIR** o **SIN EVIDENCIA SUFICIENTE** (elegir uno)
Razón con evidencia: <...>
Si falla: volver a Observar con `incident-triage`. Esta skill recomienda; no ejecuta la reversión, solo la ordena el operador.
