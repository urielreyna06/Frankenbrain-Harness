---
name: incident-triage
description: Use when something fails in production or staging (error 500, page not loading, deploy went green but the app is broken) and the team needs a disciplined investigation - runs the 6-step framework with evidence gates, severity, time-box per hypothesis, roles, mitigation first, shift handoff, a timestamped logbook and a blameless postmortem.
origin: "estudio-observabilidad (operator study doc, 2026-10-31)"
tags: [skill, observability, incident, troubleshooting]
do_not_trigger:
  - "design openapi contract"
  - "local lint formatting"
  - "new feature architecture"
---

# Incident triage

Lee `observability-context.md` (severidades, límite de tiempo, guardia); si falta, pedir `observability-context-setup`.

Compone, no duplica
- `engineering:incident-response` para el proceso general de incidentes; aquí solo la capa de observabilidad y las compuertas de evidencia.
- `product-management:stakeholder-update` para informar a no técnicos (qué se afecta, desde cuándo, a cuántos usuarios, qué se hace, próxima actualización).
- `symptom-router` para ubicar la capa y `dql-kql-translator`, `config-drift-auditor`, `cors-health-checklist`, `latency-rca` para recolectar evidencia.

## Framework de 6 pasos (siempre en este orden)

Texto literal del documento en `reference/framework-6-pasos.md`. Compuertas de esta skill:

| Paso | Compuerta antes de avanzar |
| --- | --- |
| 1. Detectar | Qué falla, desde cuándo (hora exacta) y a quién afecta; severidad provisional |
| 2. Observar | Evidencia recolectada sin cambiar nada; al menos un dato citado por capa revisada |
| 3. Analizar | Capa que falla nombrada, con el primer punto donde la realidad no coincide con lo esperado |
| 4. Hipótesis | Una causa concreta y verificable, con evidencia y confianza |
| 5. Corregir | Prohibido sin el paso 4. Un solo cambio, en el código versionado, confirmado por el operador |
| 6. Validar | `/health`, `/health/deep` y la funcionalidad real; si falla, volver a Observar, no a Corregir |

## Operación bajo presión

- Severidad (usuarios y flujo de negocio afectados), límite de tiempo por hipótesis y roles: `templates/severidad-roles.md`. Los umbrales son "a definir por el equipo".
- Mitigación rápida primero (rollback o desactivar un feature flag), solo propuesta: la ejecuta el operador. Después, la corrección definitiva.
- Una hipótesis refutada o vencida de tiempo se registra y se vuelve a Observar.
- Traspaso de turno: `templates/traspaso-turno.md`.

## Bitácora y postmortem

- Bitácora Markdown: `templates/bitacora.md` (columnas Hora, Síntoma, Evidencia, Hipótesis, Cambio, Resultado). Ejemplo del documento: `reference/bitacora-ejemplo.md`. Anotar el commit o despliegue en la columna Cambio.
- Al cierre, postmortem sin culpables: `templates/postmortem.md` (línea de tiempo, causa raíz, qué se detectó tarde, acciones con responsable). Luego, runbook con `symptom-router`.
- Crear o actualizar archivos de bitácora requiere confirmación; mientras tanto, mostrar la tabla en la conversación.

## Reglas de seguridad

1. Solo lectura por defecto. Todo cambio de código, configuración o infraestructura requiere confirmación explícita del operador, uno por vez.
2. Nada contra producción sin avisar; solo comandos de lectura (por ejemplo `curl -i`), anunciados antes.
3. Nunca imprimir ni guardar secretos; enmascararlos al citar logs o configuración.
4. Toda conclusión cita su evidencia y su nivel de confianza; sin evidencia, decirlo en vez de suponer.
5. Todo queda en la bitácora con hora.

## Modo dual

Primero el trabajo. Solo si el operador dice "explícame" o "modo didáctico", agregar una nota corta al final: analogía + sección de `docs/estudio-observabilidad.md`. No frenar el trabajo para enseñar.
