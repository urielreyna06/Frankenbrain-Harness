# Severidad, límite de tiempo y roles

Los umbrales los fija el equipo en `observability-context.md`. El documento de estudio
no los define: si faltan, escribir "a definir por el equipo" y no inventar números.

## Severidad
Preguntas que la fijan: ¿cuántos usuarios afecta? ¿qué flujo de negocio afecta?
| Nivel | Criterio | Respuesta esperada |
| --- | --- | --- |
| SEV1 | a definir por el equipo | a definir por el equipo |
| SEV2 | a definir por el equipo | a definir por el equipo |
| SEV3 | a definir por el equipo | a definir por el equipo |

## Límite de tiempo por hipótesis
Tiempo máximo antes de escalar o cambiar de hipótesis: a definir por el equipo.
Al vencer: registrar "refutada o sin resultado" en la bitácora y volver a Observar.

## Roles (para que no investiguen todos lo mismo)
| Rol | Qué hace | Quién |
| --- | --- | --- |
| Líder del incidente | decide, fija severidad, autoriza cambios | a definir por el equipo |
| Investigador de capa | una capa cada uno (navegador, HTTP, aplicación, plataforma, código/IaC) | a definir por el equipo |
| Escriba | mantiene la bitácora con hora | a definir por el equipo |
| Comunicación | actualiza a no técnicos con `product-management:stakeholder-update` | a definir por el equipo |
