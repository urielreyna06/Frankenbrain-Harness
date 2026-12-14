# Paquete KQL parametrizado

Estas consultas NO se han validado contra datos reales (no hay conexión a Azure en este entorno).
Sustituir los marcadores `<...>` antes de entregar; no usar `let` (sintaxis no verificada aquí).
Solo leen datos. Ventana por defecto: `ago(30m)`; la telemetría puede tardar de 1 a 3 minutos en aparecer en Logs.

Las cuatro consultas base vienen del documento de estudio (ver `queries/kql-doc.md`, esquema clásico).
Variantes de abajo: esquema workspace = mismo orden, con nombres de `reference/campos.md`
(sustitución de nombres, no validada contra datos reales).

## Parámetros
`<VENTANA>` p. ej. 30m | `<OPERATION_ID>` | `<TARGET>` | `<ENTORNO>` (filtro por `cloud_RoleName` o `AppRoleName`: el nombre del rol por entorno es "a definir por el equipo")

## 1. ¿Qué está fallando? (clásico)
```
requests | where timestamp > ago(<VENTANA>) and success == false | summarize total = count() by name, resultCode | order by total desc
```
Workspace (no validada)
```
AppRequests | where TimeGenerated > ago(<VENTANA>) and Success == false | summarize total = count() by Name, ResultCode | order by total desc
```

## 2. ¿Qué excepción y con qué mensaje? (clásico)
```
exceptions | where timestamp > ago(<VENTANA>) | summarize total = count() by type, outerMessage | order by total desc
```
Workspace (no validada; `type` clásico no verificado, se usa `ExceptionType`)
```
AppExceptions | where TimeGenerated > ago(<VENTANA>) | summarize total = count() by ExceptionType, OuterMessage | order by total desc
```

## 3. ¿Qué dijo la app? (clásico)
```
traces | where timestamp > ago(<VENTANA>) and severityLevel >= 2 | project timestamp, severityLevel, message | order by timestamp desc
```
Workspace (no validada)
```
AppTraces | where TimeGenerated > ago(<VENTANA>) and SeverityLevel >= 2 | project TimeGenerated, SeverityLevel, Message | order by TimeGenerated desc
```

## 4. ¿Falla o tarda algo externo? (clásico)
```
dependencies | where timestamp > ago(<VENTANA>) | summarize fallos = countif(success == false), p95 = percentile(duration, 95) by target
```
Workspace (no validada; `DurationMs` en milisegundos)
```
AppDependencies | where TimeGenerated > ago(<VENTANA>) | summarize fallos = countif(Success == false), p95 = percentile(DurationMs, 95) by Target
```

## 5. Correlación por operation_Id (hilo que une todo)
El documento: una operación deja huellas en cuatro tablas; filtrar por su `operation_Id` da la historia completa.
Ejecutar las cuatro, una por tabla, y ordenar por tiempo. Clásico:
```
requests | where operation_Id == "<OPERATION_ID>" | order by timestamp asc
dependencies | where operation_Id == "<OPERATION_ID>" | order by timestamp asc
exceptions | where operation_Id == "<OPERATION_ID>" | order by timestamp asc
traces | where operation_Id == "<OPERATION_ID>" | order by timestamp asc
```
Workspace: `AppRequests`, `AppDependencies`, `AppExceptions`, `AppTraces` con `OperationId` y `TimeGenerated`.
Unir las cuatro en una sola consulta (`union`): pendiente de verificar.
En el portal: Failures -> elegir el request -> "End-to-end transaction details".

## 6. Variantes por entorno o dependencia
Añadir `and cloud_RoleName == "<ENTORNO>"` (clásico) o `and AppRoleName == "<ENTORNO>"` (workspace) a cualquiera de las anteriores. Por dependencia: `where target == "<TARGET>"` / `Target == "<TARGET>"`.

## 7. Paquete consulta guardada + alerta + panel
Solo propuesta en texto: la consulta (esta página), la regla de alerta con umbral "a definir por el equipo" (ver `slo-alert-designer`) y el panel. Crear la alerta o el panel en Azure requiere confirmación explícita y no se hace desde esta skill.
