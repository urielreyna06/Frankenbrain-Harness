---
name: release-validation
description: Use when a deploy or terraform apply just finished or is about to run and someone must decide seguir or revertir with evidence - pre-deploy review of terraform plan or git diff, post-deploy checks of /health, /health/deep, /api/status, smoke test of the critical flow, errors and latency against baseline; never executes a rollback.
origin: "estudio-observabilidad (operator study doc, 2026-10-31)"
tags: [skill, observability, release, deploy]
do_not_trigger:
  - "design SLO alert rules"
  - "author a github actions pipeline"
  - "trace a latency alert to a slow query"
---

# Release validation

Lee `observability-context.md` (endpoints de salud, flujo crítico, línea base); si falta, pedir `observability-context-setup`.

Compone, no duplica
- `engineering:deploy-checklist` para la checklist general de despliegue.
- `ecc:canary-watch` para el monitoreo posterior a un despliegue (endpoints, consola, regresiones).
- Esta skill aporta la capa de observabilidad y el veredicto con evidencia.

## Antes del despliegue (revisión del cambio de infraestructura)

Entrada: salida de `terraform plan` o `git diff`. Revisar y reportar:
1. Qué recursos se destruyen o recrean.
2. Cambios de configuración que afectan a la app (nombres de variables, URLs, orígenes CORS).
3. Un solo cambio por despliegue; si hay más de uno, decirlo.
4. Plan de reversión escrito antes de desplegar.
No se ejecuta `terraform` desde esta skill; el operador pega el plan.

## Después del despliegue

1. `/health`, `/health/deep` y `/api/status` (comandos de solo lectura; avisar antes si es producción).
2. Prueba de humo del flujo crítico definido en el contexto.
3. Tasa de errores y latencia de los primeros minutos frente a la línea base ("a definir por el equipo" si no existe). La telemetría puede tardar de 1 a 3 minutos en aparecer.
4. Plantilla de resultado: `templates/veredicto.md`.

## Veredicto

SEGUIR, REVERTIR o SIN EVIDENCIA SUFICIENTE, con la evidencia y la confianza. Si la validación falla: volver a Observar con `incident-triage` (y `config-drift-auditor` si es una variable faltante). La skill recomienda revertir pero no ejecuta nada: la reversión la ordena y la ejecuta el operador.

## Reglas de seguridad

1. Solo lectura por defecto. Todo cambio de código, configuración o infraestructura requiere confirmación explícita del operador, uno por vez.
2. Nada contra producción sin avisar; solo comandos de lectura (por ejemplo `curl -i`), anunciados antes.
3. Nunca imprimir ni guardar secretos; enmascararlos al citar logs o configuración.
4. Toda conclusión cita su evidencia y su nivel de confianza; sin evidencia, decirlo en vez de suponer.
5. Todo queda en la bitácora con hora.

## Modo dual

Primero el trabajo. Solo si el operador dice "explícame" o "modo didáctico", agregar una nota corta al final: analogía + sección de `docs/estudio-observabilidad.md`. No frenar el trabajo para enseñar.
