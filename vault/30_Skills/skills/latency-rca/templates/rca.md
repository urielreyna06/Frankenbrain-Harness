# RCA de latencia: <servicio>

Hora: <HH:MM>   Ventana analizada: <inicio - fin>   Línea base: <valor o "a definir por el equipo">

Recorrido (cada paso con su evidencia citada y nivel de confianza)

| Paso | Qué se mira | Dato observado | Confianza |
| --- | --- | --- | --- |
| 1. Alerta | qué métrica saltó y cuándo | | |
| 2. Service flow | qué servicio concentra el salto de latencia | | |
| 3. Traza (PurePath o End-to-end transaction details) | qué salto de la traza tarda | | |
| 4. Dependencia o consulta lenta | llamada o SQL lento | | |
| 5. Causa raíz | primera causa verificable | | |

Cambio que se propone (uno solo, requiere confirmación del operador): <...>
Cómo se valida: <p95 / p99 frente a la línea base>
