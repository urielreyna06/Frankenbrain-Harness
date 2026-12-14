---
name: observability-context-setup
description: Use when observability, incident, deploy or telemetry work starts in a project that has no observability-context.md yet or whose file is stale - interviews the operator briefly, reads the repo read-only and drafts the context file that every other observability skill reads.
origin: "estudio-observabilidad (operator study doc, 2026-10-31)"
tags: [skill, observability, context]
do_not_trigger:
  - "explain a concept from the study doc"
  - "audit terraform config drift"
  - "review a diff for logging gaps"
---

# Observability context setup

Las demás skills de observabilidad no saben nada de tu entorno. Esta crea el archivo que se lo cuenta: `observability-context.md`, en la raíz del proyecto en trabajo (no en el vault).

## Qué hace

1. Buscar `observability-context.md` en la raíz del proyecto. Si existe, leerlo y listar los campos vacíos o con fecha vieja; si no, seguir.
2. Leer el repositorio solo lectura: IaC (`main.tf`), configuración de la app, workflows de CI, README. Extraer stack, entornos y endpoints de salud con la ruta del archivo como evidencia.
3. Entrevista corta, en una sola tanda (máximo 8 preguntas), solo sobre lo que el repo no responde: recursos de Azure o tenant de Dynatrace, dueños y guardia, SLO acordados, definición de severidades, límite de tiempo por hipótesis, flujo crítico para pruebas de humo.
4. Redactar el archivo a partir de `templates/observability-context.md`. Todo dato desconocido queda como "a definir por el equipo"; no inventar números ni dueños.
5. Mostrar el borrador y esperar confirmación antes de escribir el archivo (es la única escritura de esta skill).

## Contenido

Stack, entornos, recursos de Azure o tenant de Dynatrace, endpoints de salud, dueños, SLO acordados, severidades. Plantilla: `templates/observability-context.md`.

## Límites

- Nunca guardar valores de secretos: solo el nombre de la variable y dónde vive.
- No sobrescribir un `observability-context.md` existente sin confirmación; proponer el diff.
- Las demás skills de trabajo (`incident-triage`, `release-validation`, `slo-alert-designer`, etc.) leen este archivo; si no existe, piden crearlo con esta skill.

## Reglas de seguridad

1. Solo lectura por defecto. Todo cambio de código, configuración o infraestructura requiere confirmación explícita del operador, uno por vez.
2. Nada contra producción sin avisar; solo comandos de lectura (por ejemplo `curl -i`), anunciados antes.
3. Nunca imprimir ni guardar secretos; enmascararlos al citar logs o configuración.
4. Toda conclusión cita su evidencia y su nivel de confianza; sin evidencia, decirlo en vez de suponer.
5. Todo queda en la bitácora con hora.

## Modo dual

Primero el trabajo. Solo si el operador dice "explícame" o "modo didáctico", agregar una nota corta al final: analogía + sección de `docs/estudio-observabilidad.md`. No frenar el trabajo para enseñar.
