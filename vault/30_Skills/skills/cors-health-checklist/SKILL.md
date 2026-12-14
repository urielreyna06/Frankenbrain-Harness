---
name: cors-health-checklist
description: Use when Postman or curl works but the browser blocks the response (CORS), when /health, /health/deep or /api/status must be audited, or when health endpoints need designing - read-only audit with curl Origin and OPTIONS preflight, code only after operator approval.
origin: "estudio-observabilidad (operator study doc, 2026-10-31)"
tags: [skill, observability, cors, health]
do_not_trigger:
  - "compare terraform app settings with code variables"
  - "design SLIs and alert thresholds"
  - "trace a slow request to a dependency"
---

# CORS and health checklist

Lee `observability-context.md` (URLs por entorno, orígenes, endpoints de salud); si falta, pedir `observability-context-setup`.

## Auditoría (solo lectura)

1. Leer la configuración real: backend, plataforma (CORS del App Service) e IaC. Solo nombres y orígenes; nada de secretos.
2. Ejecutar la checklist `templates/checklist.md`: `curl -i` con cabecera Origin, preflight OPTIONS y los tres endpoints. Si el objetivo es producción, avisar antes de lanzar cada comando.
3. Conceptos y reglas literales del documento: `reference/cors-y-health.md` (origen exacto con https y sin "/" final; nunca "*" con credenciales; no mezclar el CORS de la plataforma con el del código; validar en el navegador, no en Postman).
4. Resultado por ítem con evidencia y confianza. Un ítem sin evidencia se marca "sin evidencia".

## Los tres niveles de salud

`/health` (liveness), `/health/deep` (readiness: configuración y dependencias) y `/api/status` (release lista, con feature flags). "Responde" no significa "está listo".

## Constructor de endpoints de salud (absorbe health-endpoints-builder)

Requiere aprobación del operador antes de escribir código:
1. Leer el backend y sus dependencias; proponer el diseño de `/health`, `/health/deep` y `/api/status` y las pruebas, sin escribir nada.
2. Esperar aprobación explícita. Luego, un archivo o cambio a la vez, con pruebas primero (rojo, verde).
3. `/health/deep` nunca devuelve valores de configuración ni secretos, solo estado por dependencia.
4. Qué verifica cada dependencia y los feature flags: "a definir por el equipo".

## Si falla

No desactivar la seguridad (CORS "*") para salir del paso. Registrar el resultado en la bitácora y volver a Observar con `incident-triage`.

## Reglas de seguridad

1. Solo lectura por defecto. Todo cambio de código, configuración o infraestructura requiere confirmación explícita del operador, uno por vez.
2. Nada contra producción sin avisar; solo comandos de lectura (por ejemplo `curl -i`), anunciados antes.
3. Nunca imprimir ni guardar secretos; enmascararlos al citar logs o configuración.
4. Toda conclusión cita su evidencia y su nivel de confianza; sin evidencia, decirlo en vez de suponer.
5. Todo queda en la bitácora con hora.

## Modo dual

Primero el trabajo. Solo si el operador dice "explícame" o "modo didáctico", agregar una nota corta al final: analogía + sección de `docs/estudio-observabilidad.md`. No frenar el trabajo para enseñar.
