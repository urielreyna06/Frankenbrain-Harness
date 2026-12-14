# observability-context.md

> Plantilla. Vive en la raíz del proyecto en trabajo, no en el vault. Todo lo desconocido queda
> como "a definir por el equipo". Nunca escribir valores de secretos: solo el nombre de la
> variable y dónde vive.

Última revisión: <FECHA> por <PERSONA>

## Stack
- Frontend: <tecnología, cómo se compila, dónde se incrusta la URL del backend>
- Backend: <tecnología, host>
- Base de datos / dependencias externas: <lista>

## Entornos
| Entorno | URL frontend | URL backend | Recurso (App Service / Pod) | Producción |
| --- | --- | --- | --- | --- |
| dev | a definir por el equipo | a definir por el equipo | a definir por el equipo | no |
| prod | a definir por el equipo | a definir por el equipo | a definir por el equipo | sí |

## Herramientas de observabilidad
- Azure: suscripción / Resource Group / Application Insights: <nombres> (esquema: clásico o basado en workspace)
- Dynatrace: tenant: <nombre> (Playground si es estudio)
- Dónde se mira primero: <Failures / Exceptions / Log stream / Live Metrics / Service flow>

## Endpoints de salud
| Endpoint | Existe | Qué verifica |
| --- | --- | --- |
| /health | a definir por el equipo | liveness |
| /health/deep | a definir por el equipo | readiness |
| /api/status | a definir por el equipo | release lista, feature flags |

## Dueños
- Guardia: a definir por el equipo
- Dueño del servicio: a definir por el equipo

## SLO acordados
a definir por el equipo (ver `slo-alert-designer`)

## Severidades
| Nivel | Criterio (usuarios y flujo de negocio afectados) | Respuesta esperada |
| --- | --- | --- |
| SEV1 | a definir por el equipo | a definir por el equipo |
| SEV2 | a definir por el equipo | a definir por el equipo |
| SEV3 | a definir por el equipo | a definir por el equipo |

## Límite de tiempo por hipótesis antes de escalar
a definir por el equipo

## Runbooks
Directorio: `runbooks/` (ajustar si es otro)

## Flujo crítico para pruebas de humo
a definir por el equipo
