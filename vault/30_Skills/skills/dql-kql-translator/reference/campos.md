# Nombres de campos: Dynatrace vs Application Insights clásico vs basado en workspace

Fuentes (descargadas el 2026-10-31):
- SD = https://docs.dynatrace.com/docs/semantic-dictionary/fields
- AI-migr = https://learn.microsoft.com/en-us/azure/azure-monitor/app/convert-classic-resource
- AI-model = https://learn.microsoft.com/en-us/azure/azure-monitor/app/data-model-complete
- AM-tbl = https://learn.microsoft.com/en-us/azure/azure-monitor/reference/tables/apprequests (y appexceptions, apptraces, appdependencies)

Preguntar siempre qué esquema usa el operador (clásico o basado en workspace) antes de generar KQL.

| Concepto | AI clásico | Basado en workspace | Dynatrace | Fuente |
| --- | --- | --- | --- | --- |
| Tabla de requests | `requests` | `AppRequests` | `fetch spans` (ver filas siguientes) | AI-migr; AM-tbl; SD |
| Tabla de excepciones | `exceptions` | `AppExceptions` | pendiente de verificar | AI-migr |
| Tabla de trazas | `traces` | `AppTraces` | logs: `loglevel`, `content` | AI-model; SD |
| Tabla de dependencias | `dependencies` | `AppDependencies` | pendiente de verificar | AM-tbl (el mapeo clásico no se leyó) |
| Tiempo | `timestamp` | `TimeGenerated` (datetime) | `timestamp` (stable, epoch en nanosegundos) | AI-migr; SD |
| Id de operación | `operation_Id` | `OperationId` | pendiente de verificar | AI-migr; AM-tbl |
| Código de resultado | `resultCode` | `ResultCode` (string) | no verificado | AI-migr; AM-tbl |
| Duración | `duration` (real; unidad pendiente de verificar) | `DurationMs` (real, milisegundos) | `duration` (tipo duration, nanosegundos) | AI-migr; AM-tbl; SD |
| Éxito | `success` | `Success` (bool) | `request.is_failed` (deprecated; usar `transaction.is_failed` junto con `transaction.is_endpoint_request`; solo en el span raíz del request) | AI-migr; AM-tbl; SD |
| Nombre | `name` | `Name` | `span.name` (stable) | AI-migr; SD |
| Rol de servicio | `cloud_RoleName` | `AppRoleName` | `dt.entity.service` (deprecated; usar `dt.smartscape.service`) | AI-migr; SD |
| Propiedades | `customDimensions` | `Properties` | pendiente de verificar | AI-migr |
| Mensaje de traza | `message` | `Message` | `content` (logs) | AI-migr; DQLc selection (ejemplo fieldsRename) |
| Severidad | pendiente de verificar | `SeverityLevel` (int) | `loglevel` (stable: ERROR, INFO, TRACE) | AM-tbl; SD |
| Tipo de excepción | pendiente de verificar | `ExceptionType`, `OuterMessage` | pendiente de verificar | AM-tbl appexceptions |
| Destino de dependencia | `target` | `Target` (y `Data` guarda URI o SQL completo) | pendiente de verificar | AI-migr; AM-tbl appdependencies |

Advertencias que el traductor debe emitir
1. `request.is_failed` y `dt.entity.service` están marcados deprecated en el diccionario semántico actual. Ofrecer el reemplazo indicado y avisar; no emitirlos en silencio.
2. Unidades de tiempo: en el esquema workspace `DurationMs` está en milisegundos; en Dynatrace `duration` está en nanosegundos. Al traducir umbrales o promedios entre plataformas, convertir y decirlo explícitamente (1 ms = 1.000.000 ns). Es el error de traducción más probable.
3. `timestamp` (clásico y Dynatrace) frente a `TimeGenerated` (workspace).
