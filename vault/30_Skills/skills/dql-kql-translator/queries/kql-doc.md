# Consultas KQL del documento de estudio

> Copia literal de `docs/estudio-observabilidad.md` l.203-212. No parafrasear; si el documento cambia, volver a copiar (ver `observability-study`, sección actualizar documento).

KQL es el idioma para hacerle preguntas a los datos de Azure Monitor, Log Analytics y Application Insights. Solo consulta, nunca modifica datos. Tiene la misma idea que DQL: empiezas por una tabla (`requests`, `exceptions`, `traces`, `dependencies`) y encadenas pasos con el pipe.

| Pregunta | Consulta KQL |
| --- | --- |
| ¿Qué está fallando? | `requests \| where timestamp > ago(30m) and success == false \| summarize total = count() by name, resultCode \| order by total desc` |
| ¿Qué excepción y con qué mensaje? | `exceptions \| where timestamp > ago(30m) \| summarize total = count() by type, outerMessage \| order by total desc` |
| ¿Qué dijo la app? | `traces \| where timestamp > ago(30m) and severityLevel >= 2 \| project timestamp, severityLevel, message \| order by timestamp desc` |
| ¿Falla o tarda algo externo? | `dependencies \| where timestamp > ago(30m) \| summarize fallos = countif(success == false), p95 = percentile(duration, 95) by target` |

**operation\_Id es el hilo que une todo.** Una sola operación deja huellas en cuatro tablas (request, dependencia, excepción y traza). Si filtras por su `operation_Id` ves la historia completa en orden, como todas las páginas de un mismo expediente. En el portal: Failures → elegir el request → "End-to-end transaction details".

