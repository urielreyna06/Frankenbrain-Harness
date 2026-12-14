# DQL del documento de estudio

> Copia literal de `docs/estudio-observabilidad.md` l.121-139. No parafrasear; si el documento cambia, volver a copiar (ver `observability-study`, sección actualizar documento).

Cuando una métrica te dice que algo está mal, el log te dice exactamente **qué** pasó. DQL se lee como una receta, paso a paso, con el pipe como "y luego":

| Comando | Qué hace | Analogía |
| --- | --- | --- |
| `fetch` | Elige la fuente (logs, spans, entidades) | Abrir el cajón correcto |
| `filter` | Reduce según condiciones | Quedarte solo con las cartas rojas |
| `fields` | Elige o calcula las columnas a mostrar | Decidir qué datos copiar |
| `summarize` | Agrega: count(), avg(), by:{...} | Contar cuántas cartas hay de cada color |
| `sort` y `limit` | Ordena y acota el resultado | Ver solo las 10 primeras |

```text
fetch logs, from: -1h
| filter k8s.node.name == "aks-prod-node-07"
| filter loglevel == "ERROR"
| summarize errores = count(), by:{k8s.pod.name}
| sort errores desc
```

Lectura en español: "busca los logs de la última hora, quédate con los del nodo 07, solo los de error, cuenta los errores por Pod y muéstrame primero al Pod con más errores". Así se cierra el círculo: infraestructura (dónde) → servicio (qué proceso) → traza (qué es lento) → log (por qué exactamente), con DQL como hilo que conecta las cuatro.

