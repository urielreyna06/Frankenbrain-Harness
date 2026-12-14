---
name: dql-kql-translator
description: Use when a query must be translated between DQL (Dynatrace) and KQL (Azure Monitor or Application Insights), when dashboards or alerts are migrated, when a parameterized KQL query is needed from a question in Spanish (requests, exceptions, traces, dependencies, operation_Id correlation) or when the user asks what a query line does.
origin: "estudio-observabilidad (operator study doc, 2026-10-31)"
tags: [skill, observability, dql, kql]
do_not_trigger:
  - "design SLO alert rules from golden signals"
  - "explain observability concepts with a quiz"
  - "find the slow dependency behind a latency alert"
---

# DQL <-> KQL translator

Lee `observability-context.md` (esquema de Application Insights, clásico o workspace); si no consta, preguntar. Solo consultas de lectura.

## Flujo

1. Fijar dirección (DQL a KQL o KQL a DQL) y esquema KQL.
2. Traducir línea por línea usando solo `reference/mapeo-dql-kql.md` (filas verificadas con su URL). Cada línea recibe exact, approx o none. Operador o función fuera de esa tabla: escribir "pendiente de verificar" y consultar la documentación oficial antes de afirmar.
3. Nombres de campos: `reference/campos.md`. Avisar siempre de los campos deprecated de Dynatrace (`request.is_failed`, `dt.entity.service`) y de ms (`DurationMs`) frente a ns (`duration`).
4. Explicar cada línea en lenguaje simple y entregar el informe con `templates/informe-traduccion.md` (exact / approx / none, advertencias, pendientes).
5. Decir en cada entrega que la consulta no se ha validado contra datos reales: no hay conexión a Dynatrace ni a Azure en este entorno. Las plantillas no validadas se rotulan así.

## Constructor de consultas KQL (absorbe kql-query-builder)

- Paquete parametrizado: `queries/kql-pack.md` (las 4 consultas de bolsillo, variantes por ventana, entorno y dependencia, y correlación por `operation_Id` en las cuatro tablas).
- Consultas originales del documento: `queries/kql-doc.md`; DQL del documento: `reference/dql-doc.md`.
- Paquete consulta guardada + alerta + panel: solo propuesta de texto; crear alertas o paneles requiere confirmación.

## Migración de consultas reales

Procesar un dashboard o alerta consulta por consulta; el informe final cuenta cuántas fueron exact, approx y none, y lista lo "pendiente de verificar".

## Reglas de seguridad

1. Solo lectura por defecto. Todo cambio de código, configuración o infraestructura requiere confirmación explícita del operador, uno por vez.
2. Nada contra producción sin avisar; solo comandos de lectura (por ejemplo `curl -i`), anunciados antes.
3. Nunca imprimir ni guardar secretos; enmascararlos al citar logs o configuración.
4. Toda conclusión cita su evidencia y su nivel de confianza; sin evidencia, decirlo en vez de suponer.
5. Todo queda en la bitácora con hora.

## Modo dual

Primero el trabajo. Solo si el operador dice "explícame" o "modo didáctico", agregar una nota corta al final: analogía + sección de `docs/estudio-observabilidad.md`. No frenar el trabajo para enseñar.
