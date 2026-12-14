---
name: symptom-router
description: Use when the user describes a visible symptom (empty list, API 500, missing setting, Postman works but the browser does not, wrong URL, 404 or 415) and needs the layer to inspect first, the evidence to expect and where to look, or when a closed incident should become a runbook.
origin: "estudio-observabilidad (operator study doc, 2026-10-31)"
tags: [skill, observability, symptoms, runbook]
do_not_trigger:
  - "trace a slow service to its dependency"
  - "audit CORS preflight and health endpoints"
  - "run the full incident triage workflow"
---

# Symptom router

Lee `observability-context.md` (ruta de runbooks, herramientas); si falta, pedir `observability-context-setup`.

## Flujo

1. Consultar primero los runbooks propios (directorio `runbooks/` del proyecto, o el que indique el contexto). Si un síntoma ya ocurrió, mostrar el incidente anterior y su solución antes de investigar desde cero. Sin runbooks, decirlo.
2. Clasificar el síntoma con el mapa literal del documento: `reference/mapa-sintomas.md` (500, variable de entorno, URL mal configurada, integración, CORS; incluye cómo leer un stack trace y las trampas por caso).
3. Responder con: capa, primera evidencia esperada, dónde mirar y la siguiente skill.
4. "La ausencia de evidencia también es evidencia": si el backend no registra ningún request, el problema ocurre antes de llegar a él.

## Siguiente skill según el síntoma

| Síntoma | Siguiente |
| --- | --- |
| Postman funciona, el navegador no | `cors-health-checklist` |
| Variable o setting no encontrado, app verde pero rota | `config-drift-auditor` |
| Lista vacía y el backend no recibe requests | `config-drift-auditor` (URL incrustada al compilar) |
| 404, 415 o datos mal mapeados | comparar contra el contrato OpenAPI con `ecc:contract-first` o `ecc:api-design` (no hay skill propia de contrato) |
| 500 genérico | `dql-kql-translator` (consulta de excepciones) |
| Algo está lento | `latency-rca` |
| Varios síntomas a la vez | `incident-triage` |

## Curar un runbook desde un incidente cerrado

1. Leer la bitácora cerrada (`incident-triage/templates/bitacora.md`) y el postmortem.
2. Proponer un runbook con `templates/runbook.md`: síntoma, primera evidencia, pasos de verificación de solo lectura y solución.
3. Mostrar el borrador; escribirlo en `runbooks/` solo con confirmación del operador y sin sobrescribir uno existente.
4. Añadir una fila al mapa de síntomas solo si el síntoma es nuevo; si no, enlazar el runbook.

## Reglas de seguridad

1. Solo lectura por defecto. Todo cambio de código, configuración o infraestructura requiere confirmación explícita del operador, uno por vez.
2. Nada contra producción sin avisar; solo comandos de lectura (por ejemplo `curl -i`), anunciados antes.
3. Nunca imprimir ni guardar secretos; enmascararlos al citar logs o configuración.
4. Toda conclusión cita su evidencia y su nivel de confianza; sin evidencia, decirlo en vez de suponer.
5. Todo queda en la bitácora con hora.

## Modo dual

Primero el trabajo. Solo si el operador dice "explícame" o "modo didáctico", agregar una nota corta al final: analogía + sección de `docs/estudio-observabilidad.md`. No frenar el trabajo para enseñar.
