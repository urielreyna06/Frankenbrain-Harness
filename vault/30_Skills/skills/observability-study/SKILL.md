---
name: observability-study
description: Use when the user wants to learn or review observability from the study doc - explícame a concept in three layers, a quiz or flashcards with a weak-topics log, a guided Dynatrace Playground lab - or wants to add new material (Session 2 PDF, incident lessons) to the study document.
origin: "estudio-observabilidad (operator study doc, 2026-10-31)"
tags: [skill, observability, study, tutor]
do_not_trigger:
  - "draft the observability context file for a project"
  - "find the root cause of a slow service"
  - "translate a DQL query to KQL"
---

# Observability study

Fuente de verdad: `docs/estudio-observabilidad.md`. En español; nombres de herramientas y comandos en inglés. Esta skill es el modo de estudio, no la de trabajo: no ejecuta nada contra sistemas reales.

## 1. Tutor en tres capas

Para "explícame X": buscar X en `reference/conceptos-tres-capas.md` y `reference/glosario.md` y responder con tres capas: versión para un niño de 10 años, versión técnica y ejemplo concreto. La analogía base es el doctor (termómetro = métrica, rastreo = traza, diario = log). Si X no está en el documento, decir "no está en el material" y marcar lo que se añada como "pendiente de verificar".

## 2. Quiz y tarjetas

1. Elegir tema y cantidad; preguntar desde `reference/preguntas-practica.md` (12 preguntas con respuesta corta) y el glosario.
2. Pedir la respuesta antes de mostrar la del documento; corregir citando la sección.
3. Cada fallo se anota con hora en `observability-temas-debiles.md` (formato en `templates/temas-debiles.md`), archivo local del operador y fuera del vault; crearlo solo con confirmación. Al empezar, leerlo y repasar primero los más fallados.

## 3. Laboratorio en el Dynatrace Playground

Ejercicios con objetivo y criterio de éxito: `reference/lab-ejercicios.md`. Alta de cuenta, Playground, University y curso Essentials: `reference/lab-playground.md`. La navegación exacta de la interfaz está pendiente de verificar.

## 4. Actualizar el documento de estudio (study-doc-updater)

Procedimiento: `reference/actualizar-doc.md`. Mostrar el diff y esperar confirmación antes de modificar el documento.

## Reglas de seguridad

1. Solo lectura por defecto. Todo cambio de código, configuración o infraestructura requiere confirmación explícita del operador, uno por vez.
2. Nada contra producción sin avisar; solo comandos de lectura (por ejemplo `curl -i`), anunciados antes.
3. Nunca imprimir ni guardar secretos; enmascararlos al citar logs o configuración.
4. Toda conclusión cita su evidencia y su nivel de confianza; sin evidencia, decirlo en vez de suponer.
5. Todo queda en la bitácora con hora.

## Modo dual

Primero el trabajo. Solo si el operador dice "explícame" o "modo didáctico", agregar una nota corta al final: analogía + sección de `docs/estudio-observabilidad.md`. No frenar el trabajo para enseñar.
