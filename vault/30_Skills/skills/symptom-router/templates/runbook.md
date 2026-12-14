# Runbook: <síntoma en una línea>

Origen: incidente <ID o título>, cerrado el <fecha>. Bitácora: <enlace o ruta>.

## Síntoma
<qué se ve, tal como lo describe el usuario>

## Capa y primera evidencia
- Capa: <navegador | HTTP | aplicación | plataforma | código e IaC>
- Primera evidencia esperada: <mensaje, código HTTP o excepción, enmascarado>
- Dónde mirar: <DevTools · Network / App Insights · Exceptions / Log stream / main.tf ...>

## Pasos de verificación (solo lectura)
1. <comando o consulta, con su resultado esperado>

## Solución aplicada
<un solo cambio, en el código versionado; commit o despliegue>

## Cómo validar
<`/health`, `/health/deep`, funcionalidad real>

## Trampas
<lo que se probó y no era>
