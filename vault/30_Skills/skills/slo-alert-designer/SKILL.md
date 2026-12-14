---
name: slo-alert-designer
description: Use when a service needs SLIs, SLOs and alert rules instead of alerts by intuition - proposes one SLI per golden signal (response time p95 or p99, failure rate, volume, saturation) with KQL or DQL queries, and leaves every threshold the study doc does not fix as a definir por el equipo.
origin: "estudio-observabilidad (operator study doc, 2026-10-31)"
tags: [skill, observability, slo, alerts]
do_not_trigger:
  - "triage an active production incident"
  - "translate a DQL query to KQL"
  - "review a diff for missing correlation ids"
---

# SLO and alert designer

Lee `observability-context.md` (SLO acordados, herramienta); si falta, pedir `observability-context-setup`. Solo propone.

## Las 4 señales de salud (del documento)

1. **Tiempo de respuesta.** Se mide en percentiles: p50 es lo que vive el cliente típico, p90 y p99 muestran a los clientes más lentos (el p99 es el 1% que peor lo pasa).
2. **Tasa de fallos.** Porcentaje de solicitudes que terminan en error.
3. **Throughput (volumen).** Pedidos por minuto o por segundo.
4. **Saturación.** Uso de CPU, memoria e hilos frente a su capacidad máxima.

## Flujo

1. Pedir el servicio y lo que el negocio promete al usuario.
2. Completar `templates/slo-sheet.md`: un SLI por señal, SLO propuesto, regla de alerta y consulta.
3. Umbrales: el documento no fija ninguno. Todo número que el equipo no haya dado queda como "a definir por el equipo". Prohibido inventar objetivos como 99.9%.
4. Consultas: generarlas con `dql-kql-translator` (rotuladas como no validadas contra datos reales).
5. Señalar riesgo de ruido (alerta sin acción posible) y de silencio (falla importante sin alerta).
6. Crear la alerta en la plataforma requiere confirmación explícita y no se hace desde esta skill.

## Reglas de seguridad

1. Solo lectura por defecto. Todo cambio de código, configuración o infraestructura requiere confirmación explícita del operador, uno por vez.
2. Nada contra producción sin avisar; solo comandos de lectura (por ejemplo `curl -i`), anunciados antes.
3. Nunca imprimir ni guardar secretos; enmascararlos al citar logs o configuración.
4. Toda conclusión cita su evidencia y su nivel de confianza; sin evidencia, decirlo en vez de suponer.
5. Todo queda en la bitácora con hora.

## Modo dual

Primero el trabajo. Solo si el operador dice "explícame" o "modo didáctico", agregar una nota corta al final: analogía + sección de `docs/estudio-observabilidad.md`. No frenar el trabajo para enseñar.
