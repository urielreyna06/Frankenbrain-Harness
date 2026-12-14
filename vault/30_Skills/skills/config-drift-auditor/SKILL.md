---
name: config-drift-auditor
description: Use when the app starts but a service fails to initialize (a required setting not found), when a green terraform apply leaves a broken app, or when variables used in code must be compared with App Settings and main.tf per environment, including frontend build-time URLs and misplaced secrets.
origin: "estudio-observabilidad (operator study doc, 2026-10-31)"
tags: [skill, observability, configuration, terraform]
do_not_trigger:
  - "design SLO alert rules"
  - "audit CORS preflight on health endpoints"
  - "translate a DQL query to KQL"
---

# Config drift auditor

Lee `observability-context.md` (entornos, recursos); si falta, pedir `observability-context-setup`. Solo lectura.

## Flujo

1. Inventariar las variables que el código usa (búsqueda de lecturas de configuración o entorno), con archivo y línea.
2. Leer lo definido en `main.tf` y en los archivos de configuración versionados. Para App Settings reales, usar la salida que pegue o exporte el operador; la skill no consulta la nube por su cuenta y enmascara los valores.
3. Comparar por entorno con `templates/tabla-drift.md`: variables usadas, definidas y faltantes; nombres que difieren (por ejemplo, clave distinta en IaC y en código).
4. Frontend: la URL se incrusta al compilar, así que cambiar un App Setting no basta; hay que editar, reconstruir y redesplegar. Trampas literales del documento: `reference/trampas-config.md`.
5. Secretos mal ubicados: marcar por nombre y ubicación, nunca por valor. Reglas de nombres sospechosos: heurística de esta skill (KEY, SECRET, TOKEN, PASSWORD), no viene del documento.
6. Entregar la primera diferencia como causa raíz candidata, con evidencia y confianza, y proponer un solo cambio. Nada se modifica sin confirmación.

## Cuándo se usa en un incidente

Escenario del documento: un `terraform apply` termina sin errores, todo se ve verde y `/health` responde 500. La excepción suele decir "Required setting '...' not found". Secuencia: `release-validation` detecta el fallo, esta skill compara configuración y `incident-triage` lleva el hilo.

## Reglas de seguridad

1. Solo lectura por defecto. Todo cambio de código, configuración o infraestructura requiere confirmación explícita del operador, uno por vez.
2. Nada contra producción sin avisar; solo comandos de lectura (por ejemplo `curl -i`), anunciados antes.
3. Nunca imprimir ni guardar secretos; enmascararlos al citar logs o configuración.
4. Toda conclusión cita su evidencia y su nivel de confianza; sin evidencia, decirlo en vez de suponer.
5. Todo queda en la bitácora con hora.

## Modo dual

Primero el trabajo. Solo si el operador dice "explícame" o "modo didáctico", agregar una nota corta al final: analogía + sección de `docs/estudio-observabilidad.md`. No frenar el trabajo para enseñar.
