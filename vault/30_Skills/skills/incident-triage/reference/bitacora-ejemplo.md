# Bitácora del incidente

> Copia literal de `docs/estudio-observabilidad.md` l.280-286. No parafrasear; si el documento cambia, volver a copiar (ver `observability-study`, sección actualizar documento).

**La bitácora del incidente.** Lo que no se escribe, se repite. Anota hora, síntoma, evidencia, hipótesis, cambio y resultado. Así no se prueba dos veces la misma hipótesis descartada y todo el equipo ve qué se investigó y qué falta.

| Hora | Síntoma | Evidencia | Hipótesis | Cambio | Resultado |
| --- | --- | --- | --- | --- | --- |
| 10:12 | /api/products → 500 | Exception: setting no encontrado | Nombre de variable distinto en IaC | Renombrar clave en main.tf | Resuelto |
| 10:31 | Lista vacía en UI | Network: host inexistente | URL de producción incorrecta | Editar env y rebuild | Resuelto |
| 10:44 | /health/deep degradado | traces: chequeo interno no pasa | Configuración incompleta para producción | Sin cambio aún | En análisis |

