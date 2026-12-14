---
name: latency-rca
description: Use when a service is slow (latency alert, checkout went from 400 ms to 2.1 s, está lento) and the cause must be traced from alert to service to trace to slow dependency or query, including the Kubernetes drill-down from node to Pods to service to trace to log.
origin: "estudio-observabilidad (operator study doc, 2026-10-31)"
tags: [skill, observability, latency, kubernetes]
do_not_trigger:
  - "translate a DQL query to KQL"
  - "decide whether to roll back a deploy"
  - "an API returns 500 with an empty list"
---

# Latency RCA

Lee `observability-context.md` (servicio, línea base, herramienta); si falta, pedir `observability-context-setup`.

Compone: `ecc:latency-critical-systems` para decisiones de diseño de baja latencia; `engineering:debug` si la causa está en el código. Aquí solo el recorrido de observabilidad.

## Recorrido (ejemplo del documento en `reference/caso-checkout.md`)

1. **Alerta.** Qué métrica saltó y cuándo; comparar con la línea base ("a definir por el equipo" si falta).
2. **Service flow.** Qué servicio concentra el salto de latencia.
3. **PurePath / traza.** Inspeccionar una traza concreta y nombrar el salto que tarda.
4. **Causa raíz.** La dependencia o consulta lenta (el ejemplo del documento: una consulta SQL sin índice).
5. Entregar con `templates/rca.md`: cada paso con dato observado y confianza. Los percentiles p95 y p99 importan más que el promedio.

## Si es Kubernetes

Recorrido nodo -> Pods -> servicio -> traza -> log con consultas DQL de cada salto: `reference/k8s-drilldown.md` (rotuladas como no validadas contra datos reales; los pasos sin consulta verificada dicen "pendiente de verificar").

## Entre plataformas

Si el operador usa Azure en vez de Dynatrace, la consulta de dependencias lentas está en `dql-kql-translator` (paquete KQL, consulta 4) y la traza se sigue por `operation_Id`.

## Cierre

Proponer un solo cambio con confirmación del operador y validar con el percentil frente a la línea base; si no mejora, volver a Observar (`incident-triage`).

## Reglas de seguridad

1. Solo lectura por defecto. Todo cambio de código, configuración o infraestructura requiere confirmación explícita del operador, uno por vez.
2. Nada contra producción sin avisar; solo comandos de lectura (por ejemplo `curl -i`), anunciados antes.
3. Nunca imprimir ni guardar secretos; enmascararlos al citar logs o configuración.
4. Toda conclusión cita su evidencia y su nivel de confianza; sin evidencia, decirlo en vez de suponer.
5. Todo queda en la bitácora con hora.

## Modo dual

Primero el trabajo. Solo si el operador dice "explícame" o "modo didáctico", agregar una nota corta al final: analogía + sección de `docs/estudio-observabilidad.md`. No frenar el trabajo para enseñar.
