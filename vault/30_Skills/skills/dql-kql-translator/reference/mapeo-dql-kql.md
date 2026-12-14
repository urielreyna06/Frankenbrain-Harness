# Mapeo DQL <-> KQL (verificado contra documentación oficial, 2026-10-31)

Solo lo que se leyó en las páginas citadas. Todo lo demás es "pendiente de verificar".
Fuentes (descargadas el 2026-10-31):
- DQLc = https://docs.dynatrace.com/docs/platform/grail/dynatrace-query-language/commands (y subpáginas /data-source-commands, /filtering-commands, /selection-and-modification-commands, /aggregation-commands, /ordering-commands, /correlation-and-join-commands, /extraction-and-parsing-commands)
- DQLf = https://docs.dynatrace.com/docs/platform/grail/dynatrace-query-language/functions (y /aggregation-functions, /mathematical-functions)
- KQLq = https://learn.microsoft.com/en-us/kusto/query/kql-quick-reference?view=azure-data-explorer
- KQL-op = https://learn.microsoft.com/en-us/kusto/query/<operador>-operator?view=azure-data-explorer (join, lookup, make-series, parse, render)
- KQL-fn = https://learn.microsoft.com/en-us/kusto/query/countif-aggregation-function?view=azure-data-explorer y https://learn.microsoft.com/en-us/kusto/query/percentiles-aggregation-function?view=azure-data-explorer (solo el título)

Leyenda de equivalencia: exact / approx / none / pendiente de verificar.

| Concepto | DQL | KQL | Equivalencia | Fuente |
| --- | --- | --- | --- | --- |
| Origen de datos | `fetch dataObject [, from, to, timeframe]` | `T \| ...` (tabla como origen) | approx | DQLc data-source; KQLq |
| Filtrar | `filter condition` (y `filterOut`) | `where Predicate` | exact (operadores de texto: pendiente de verificar) | DQLc filtering; KQLq |
| Columnas | `fields a, b` (conserva y ordena) | `project` | exact | DQLc selection; KQLq |
| Añadir columna | `fieldsAdd x = expr` | `extend x = expr` | exact | DQLc selection; KQLq |
| Agregar | `summarize [x =] agg, ... [, by: {...}]` | `summarize ... by ...` | exact en concepto; el `by` de DQL lleva llaves | DQLc aggregation; KQLq |
| Ordenar | `sort field [asc\|desc]` | sort/order by | pendiente de verificar (KQLq solo muestra `top n by`) | DQLc ordering; KQLq |
| Limitar | `limit n` (1000 por defecto, se añade solo) | `take` / `limit` / `top n by` | approx; take y limit pendientes de verificar | DQLc ordering; KQLq |
| Serie temporal desde datos crudos | `makeTimeseries [by:{...}] [interval \| bins]` (120 bins por defecto, máximo 1500, alinea a intervalos conocidos) | `make-series ... on ... step ...` | approx (DQL ajusta y alinea el intervalo) | DQLc aggregation; KQL-op make-series |
| Serie desde métricas | `timeseries` (carga, filtra y agrega métricas) | sin equivalente verificado | none (inferido, pendiente de verificar) | DQLc índice |
| Bucket de tiempo | `bin(expression, interval)` | `bin(value, roundTo)` | exact | DQLf mathematical-functions; KQLq |
| Contar condicional | `countIf(condition)` | `countif(predicate)` | exact | DQLf aggregation-functions; KQL-fn countif |
| Percentil | `percentile(expr, percentile [, weight])` | `percentile()` / `percentiles()` | approx (orden de argumentos de KQL no extraído) | DQLf aggregation-functions; KQL-fn |
| Enriquecer con otra tabla | `lookup [subquery], sourceField, lookupField, fields` | `T1 \| lookup [kind=leftouter\|inner] (T2) on ...` | approx (sintaxis distinta) | DQLc correlation-and-join; KQL-op lookup |
| Unir | `join` (y `joinNested`) | `join [kind=...] (T2) on ...` | approx; kinds de DQL y joinNested pendientes de verificar | DQLc correlation-and-join; KQL-op join |
| Extraer con patrón | `parse expression, pattern` | `parse [kind=...]` | approx (lenguaje de patrón pendiente de verificar) | DQLc extraction-and-parsing; KQL-op parse |
| Renombrar | `fieldsRename a = b` | pendiente de verificar | pendiente de verificar | DQLc selection |
| Visualizar | sin comando verificado en la consulta | `render Visualization [with (...)]` | none (inferido, pendiente de verificar) | KQLq; KQL-op render |
| Ventana de tiempo | `fetch ..., from: now() - 24h` | pendiente de verificar (p. ej. `ago()`) | pendiente de verificar | DQLc aggregation (ejemplos); el documento de estudio usa `ago(30m)` en KQL |

Reglas de uso
- Fila fuera de esta tabla: decir "pendiente de verificar" y consultar la documentación oficial antes de traducir.
- Las consultas generadas no se han validado contra datos reales (no hay conexión a Dynatrace ni a Azure en este entorno). Decirlo siempre.
- Los ejemplos DQL del documento de estudio usan `from: -1h`; esa forma relativa no se verificó en la documentación oficial. Los ejemplos oficiales leídos usan `from: now() - 24h`.
