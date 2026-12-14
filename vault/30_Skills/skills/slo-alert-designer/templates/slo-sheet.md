# Ficha SLI / SLO / alerta: <servicio>

Promesa del negocio: <lo que el negocio promete al usuario>
Hora: <HH:MM>

Todo umbral que no esté fijado en el documento ni en `observability-context.md` queda como
"a definir por el equipo". No inventar números.

| Señal dorada | SLI (qué se mide) | SLO propuesto | Regla de alerta | Consulta (KQL o DQL) |
| --- | --- | --- | --- | --- |
| Tiempo de respuesta | percentil p95 o p99 del tiempo de respuesta | a definir por el equipo | a definir por el equipo | <ver `dql-kql-translator`; sin validar> |
| Tasa de fallos | porcentaje de solicitudes que terminan en error | a definir por el equipo | a definir por el equipo | |
| Volumen (throughput) | peticiones por minuto o por segundo | a definir por el equipo | a definir por el equipo | |
| Saturación | uso de CPU, memoria e hilos frente a su capacidad máxima | a definir por el equipo | a definir por el equipo | |

## Ruido y silencio
- Qué alerta sería ruido (se dispara sin acción posible): <...>
- Qué falla importante quedaría en silencio: <...>

Crear la alerta en Azure o Dynatrace requiere confirmación explícita; esta skill solo propone.
