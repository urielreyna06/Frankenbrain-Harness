# Auditoría de configuración: <proyecto> / <entorno>

Hora: <HH:MM>   Fuentes leídas (solo lectura): <código, App Settings pegados por el operador, main.tf, workflows>
Valores: nunca se imprimen. Solo nombres de variable y dónde viven.

| Variable | Usada en código (archivo:línea) | App Settings | main.tf | Entorno | Estado | Nota |
| --- | --- | --- | --- | --- | --- | --- |
| <NOMBRE> | <ruta:línea> | definida / falta | definida / falta | <dev / prod> | ok / falta / nombre distinto / valor incrustado al compilar / secreto mal ubicado | |

## Resumen
- Faltantes: <n>   Nombres distintos: <n>   Incrustadas al compilar (frontend): <n>   Secretos mal ubicados: <n>

## Primera diferencia (causa raíz candidata)
<el primer nombre que no coincide, con evidencia citada y confianza>

## Siguiente paso
Un solo cambio propuesto, con confirmación explícita del operador antes de tocar nada.
