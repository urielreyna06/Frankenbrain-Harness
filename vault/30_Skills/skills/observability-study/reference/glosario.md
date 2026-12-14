# Glosario, trucos de memoria

> Copia literal de `docs/estudio-observabilidad.md` l.292-327. No parafrasear; si el documento cambia, volver a copiar (ver `observability-study`, sección actualizar documento).

### Glosario rápido

| Término | En una frase |
| --- | --- |
| Observabilidad | Entender por qué falla un sistema a partir de los datos que genera |
| Monitoreo | Vigilar umbrales que ya conocías de antemano |
| Métrica | Número agregado en el tiempo que describe la salud (CPU, latencia, errores) |
| Log | Evento discreto con detalle: qué pasó exactamente y cuándo |
| Traza (trace) | Recorrido completo de una solicitud por varios servicios |
| Causa raíz | El primer punto donde algo se rompió, no el síntoma visible |
| MTTR | Tiempo medio de recuperación tras una falla |
| SLA | Promesa de calidad de servicio hacia el cliente |
| SRE | Ingeniería de confiabilidad: mantener los sistemas vivos con datos |
| Grail | Lakehouse de Dynatrace donde conviven logs, métricas, trazas y eventos |
| DQL / KQL | Lenguajes de consulta de Dynatrace / Azure, ambos con encadenamiento por pipe |
| OneAgent | Agente de Dynatrace que descubre servicios automáticamente |
| Smartscape | Mapa automático de dependencias de Dynatrace |
| PurePath | Trazado de cada petición de punta a punta, sin muestreo |
| VM / Contenedor | Servidor simulado con su propio S.O. / empaque ligero que comparte el S.O. |
| Kubernetes, Pod, nodo | Orquestador de contenedores; unidad mínima que agrupa contenedores; máquina donde corren |
| Percentil (p50, p90, p99) | Tiempo de respuesta bajo el cual cae el 50%, 90% o 99% de las peticiones |
| Throughput / Saturación | Volumen de peticiones por tiempo / cercanía al límite de capacidad |
| Application Insights | Especialista APM de Azure Monitor para telemetría de aplicaciones |
| operation\_Id | Identificador que une request, dependencia, excepción y traza de una misma operación |
| Stack trace | Lista de llamadas que muestra dónde se rompió el código |
| CORS / Preflight | Regla del navegador sobre qué orígenes pueden pedir datos / consulta OPTIONS previa |
| IaC / Terraform | Infraestructura definida en código / herramienta que la aplica |
| Liveness / Readiness | ¿Está vivo el proceso? / ¿Está listo para producción? |

### Trucos de memoria

- **Qué, dónde, por qué:** métrica, traza, log.
- **Las 4 de salud:** tiempo, fallos, volumen, saturación.
- **Los 6 pasos:** Detectar, Observar, Analizar, Hipótesis, Corregir, Validar ("Don Oscar Analiza Hasta Concluir Verdades").
- **4xx = cliente, 5xx = servidor.**
- **Si falla la validación, vuelve a Observar.**

