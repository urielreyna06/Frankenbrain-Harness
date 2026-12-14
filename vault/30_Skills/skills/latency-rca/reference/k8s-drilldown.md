# Recorrido Kubernetes: nodo -> Pods -> servicio -> traza -> log

Estas plantillas DQL NO se han validado contra datos reales. Solo leen. Reemplazar `<...>` antes de entregar.
Origen del recorrido: documento de estudio (sección "De un servidor a Kubernetes" y "Logs y DQL").
Los comandos (`fetch`, `filter`, `summarize`, `sort`, `limit`) y `percentile` están verificados en la documentación oficial (ver `dql-kql-translator`, `reference/mapeo-dql-kql.md`). La forma `from: -1h` es la del documento de estudio y no se verificó en la documentación oficial.

## 1. Nodo: ¿qué nodo concentra errores?
```
fetch logs, from: -1h
| filter loglevel == "ERROR"
| summarize errores = count(), by:{k8s.node.name}
| sort errores desc
| limit 10
```

## 2. Pods: ¿qué Pod del nodo tiene más errores? (consulta del documento)
```
fetch logs, from: -1h
| filter k8s.node.name == "<NODO>"
| filter loglevel == "ERROR"
| summarize errores = count(), by:{k8s.pod.name}
| sort errores desc
```

## 3. Por namespace (consulta de práctica del documento)
```
fetch logs | filter k8s.namespace.name == "<NAMESPACE>" | filter loglevel == "ERROR" | summarize errores = count(), by:{k8s.pod.name} | sort errores desc
```

## 4. Servicio
Qué servicio corre en ese Pod: usar Smartscape / Service flow en la interfaz. La consulta DQL Pod -> servicio queda pendiente de verificar.
`dt.entity.service` está deprecated; el reemplazo según el diccionario semántico es `dt.smartscape.service` (https://docs.dynatrace.com/docs/semantic-dictionary/fields).

## 5. Traza: ¿qué operación es lenta?
```
fetch spans, from: -1h
| filter span.name == "<OPERACION>"
| summarize p95 = percentile(duration, 95), by:{span.name}
| sort p95 desc
| limit 20
```
`duration` está en nanosegundos (1 ms = 1.000.000 ns). Para inspeccionar una traza concreta: PurePath en la interfaz.

## 6. Log de la traza
Campo que enlaza log y traza: pendiente de verificar. Mientras tanto, filtrar logs por servicio y ventana de la traza.
