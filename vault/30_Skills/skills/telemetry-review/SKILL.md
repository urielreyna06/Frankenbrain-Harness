---
name: telemetry-review
description: Use when reviewing a diff or pull request for observability gaps (unstructured logs, missing correlation id, swallowed exceptions, a 500 without a logged exception, secrets or personal data in logs) or when a new service needs a readiness checklist before launch.
origin: "estudio-observabilidad (operator study doc, 2026-10-31)"
tags: [skill, observability, review, readiness]
do_not_trigger:
  - "design SLO alert rules"
  - "validate a release after deploy"
  - "find the layer to inspect for an API 404"
---

# Telemetry review

Lee `observability-context.md` (correlación usada, herramienta de logs); si falta, pedir `observability-context-setup`. Solo lectura.

Compone: para revisión general de código usar `ecc:code-reviewer` o `python-reviewer`; para secretos `ecc:security-review`. Esta skill solo mira la instrumentación.

## Revisión de un diff o PR

Leer el diff y reportar con `templates/review.md`, un hallazgo por fila con archivo:línea:
1. Logs sin estructura o sin contexto.
2. Falta de id de correlación (`operation_Id`) propagado entre servicios.
3. Excepciones tragadas.
4. 500 sin excepción registrada.
5. Secretos o datos personales en logs (enmascarar al citar).
6. Nivel de log inadecuado.
Severidad CRITICAL / HIGH / MEDIUM / LOW. Una categoría sin hallazgos se declara, no se omite.

## Preparación para el lanzamiento (observability-readiness-review)

Servicio nuevo: completar `reference/readiness-checklist.md` con aprobado o pendiente por ítem y evidencia. Cualquier pendiente impide declararlo listo.

## Para entender qué evidencia debe dejar el código

Capas y dónde mirar en cada una: `reference/donde-esta-la-evidencia.md`. Si el código falla sin dejar evidencia en su capa, ese es el hallazgo.

## Después

Cambios sugeridos son propuestas; aplicarlos requiere confirmación, uno por vez. Para nuevos endpoints de salud, ver `cors-health-checklist`; para alertas, `slo-alert-designer`.

## Reglas de seguridad

1. Solo lectura por defecto. Todo cambio de código, configuración o infraestructura requiere confirmación explícita del operador, uno por vez.
2. Nada contra producción sin avisar; solo comandos de lectura (por ejemplo `curl -i`), anunciados antes.
3. Nunca imprimir ni guardar secretos; enmascararlos al citar logs o configuración.
4. Toda conclusión cita su evidencia y su nivel de confianza; sin evidencia, decirlo en vez de suponer.
5. Todo queda en la bitácora con hora.

## Modo dual

Primero el trabajo. Solo si el operador dice "explícame" o "modo didáctico", agregar una nota corta al final: analogía + sección de `docs/estudio-observabilidad.md`. No frenar el trabajo para enseñar.
