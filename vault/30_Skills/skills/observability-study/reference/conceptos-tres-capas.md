# Conceptos clave (fuente de las tres capas)

> Copia literal de `docs/estudio-observabilidad.md` l.36-76 l.82-93 l.163-185. No parafrasear; si el documento cambia, volver a copiar (ver `observability-study`, sección actualizar documento).

Las tres señales (métricas, logs y trazas) responden tres preguntas distintas. Juntas te llevan de "algo está mal" a "esto es lo que está mal".

| Señal | Pregunta que responde | Para un niño de 10 años | Versión técnica | Ejemplo real del material |
| --- | --- | --- | --- | --- |
| **Métricas** | ¿QUÉ está mal? | El termómetro: un número que dice si todo está sano | Valores numéricos agregados en el tiempo (CPU, latencia, tasa de error) | CPU al 87% en el host web-03 durante 5 minutos |
| **Trazas** | ¿DÓNDE está el problema? | El rastreo de un paquete: ves por cada ciudad que pasó y dónde se demoró | El recorrido completo de una solicitud por varios servicios, con el tiempo de cada salto | Un checkout pasa por 6 microservicios y tarda 1.8 s |
| **Logs** | ¿POR QUÉ ocurrió? | El diario del programa: apunta todo lo que hace, con la hora | Eventos discretos con todo el detalle y contexto | "Error 500 al conectar con la base de datos a las 14:32:07" |

**Regla para recordar:** la métrica te avisa, la traza te señala el lugar y el log te cuenta la razón.

### Observabilidad de punta a punta (end-to-end)

Imagina seguir una pizza desde que la pides en el celular hasta que llega a tu puerta. Observabilidad end-to-end es ver todo ese camino: desde el primer clic del usuario en el navegador hasta la base de datos, pasando por cada servicio, API, contenedor y servidor. Dynatrace lo organiza en capas:

| Capa | Qué vigila | Siglas |
| --- | --- | --- |
| Frontend | La experiencia real del usuario en navegador o móvil | RUM (Real User Monitoring) |
| Aplicación | El rendimiento de servicios, APIs y microservicios | APM (Application Performance Monitoring) |
| Infraestructura | Hosts, Kubernetes, contenedores y nubes |  |
| Red y base de datos | Consultas lentas y cuellos de botella de red |  |

El resultado es un mapa automático de cómo se conecta todo (en Dynatrace se llama Smartscape), así que ves el impacto real de cualquier incidente.

### Las 4 señales de salud de un servicio

Un **servicio** es cualquier proceso que atiende solicitudes: una API, un microservicio, una función. Piensa en un cocinero de restaurante. Para saber si está sano, miras cuatro cosas:

1. **Tiempo de respuesta.** ¿Cuánto tarda en entregar el plato? Se mide en percentiles: p50 es lo que vive el cliente típico, p90 y p99 muestran a los clientes más lentos (el p99 es el 1% que peor lo pasa).
2. **Tasa de fallos.** De cada 100 platos, ¿cuántos salen mal? Es el porcentaje de solicitudes que terminan en error.
3. **Throughput (volumen).** ¿Cuántos pedidos atiende por minuto o por segundo?
4. **Saturación.** ¿Qué tan cerca está de su límite? Es el uso de CPU, memoria e hilos frente a su capacidad máxima.

Dynatrace calcula estas cuatro señales solo, para cada servicio que detecta.

### ¿Por qué le importa esto a una empresa?

- **Resolver más rápido (MTTR).** MTTR es el tiempo medio de recuperación: cuánto tardas en arreglar algo desde que se rompe. Bajarlo de horas a minutos reduce el costo económico y de reputación.
- **Mejor experiencia.** Un segundo extra de espera puede significar ventas perdidas.
- **Cumplir acuerdos (SLA).** Un SLA es la promesa de calidad que la empresa hace a sus clientes; con datos precisos se cumple de forma proactiva, no reactiva.
- **Menos "apagar incendios".** Los equipos DevOps y SRE detectan los problemas antes de que lleguen a los usuarios y dedican ese tiempo a mejorar el producto.
- **Cambios seguros.** Cada despliegue nuevo se valida en tiempo real.

### Las piezas de Dynatrace

| Pieza | Para un niño de 10 años | Versión técnica |
| --- | --- | --- |
| **OneAgent** | Un espía amigable que se instala una vez y empieza a anotar todo | Agente que se instala en el servidor y detecta servicios y procesos sin configurar nada a mano |
| **Grail** | Una biblioteca gigante donde logs, métricas y trazas viven juntos y se pueden cruzar | Lakehouse de datos de Dynatrace: guarda logs, métricas, trazas y eventos de seguridad con el mismo contexto |
| **DQL** | El idioma para hacerle preguntas a la biblioteca | Dynatrace Query Language: consulta todo Grail encadenando comandos con el operador pipe ( \| ) |
| **Smartscape** | Un mapa vivo que se dibuja solo | Topología automática: descubre y conecta en tiempo real hosts, VMs, contenedores, procesos y servicios |
| **PurePath** | Seguir cada paquete, siempre | Trazado distribuido que captura cada solicitud de punta a punta, con precisión de código y sin muestreo |
| **Dynatrace Intelligence** | El doctor que junta todas las pistas | Motor de IA que correlaciona los datos y detecta la causa raíz de los problemas |

Grail alimenta tres salidas: dashboards y notebooks para explorar, Dynatrace Intelligence para encontrar la causa raíz, y alertas y workflows para reaccionar.

### Las piezas de la nube, una por una

| Concepto | Para un niño de 10 años | Versión técnica |
| --- | --- | --- |
| **Microsoft Azure** | Alquilar computadoras por internet en vez de comprarlas | Plataforma de nube de Microsoft: cómputo, almacenamiento, redes, IA, analítica y seguridad bajo demanda, sin servidores físicos propios |
| **Resource Group** | Una caja con etiqueta donde guardas todo lo de un mismo proyecto | Contenedor lógico que agrupa recursos relacionados para aplicar permisos, controlar costos y simplificar el mantenimiento |
| **Azure App Service** | Un lugar ya armado donde "vive" tu página o API; Azure cuida las paredes | Plataforma administrada para ejecutar apps web y APIs sin gestionar servidores ni sistemas operativos |
| **API** | El mesero: lleva tu pedido a la cocina y te trae la respuesta | Application Programming Interface: reglas para que aplicaciones distintas intercambien información |
| **Frontend y backend** | El comedor (lo que ves) y la cocina (donde se prepara todo) | Frontend: interfaz del usuario. Backend: procesa datos y aplica la lógica de negocio. Se comunican por una API |
| **DevOps** | Que los que cocinan y los que sirven trabajen como un solo equipo | Cultura que integra desarrollo y operaciones: planificar, desarrollar, probar, desplegar, monitorear y mejorar, en ciclo |
| **IaC (Infraestructura como Código)** | Una receta escrita para armar tu cocina idéntica cada vez | Definir infraestructura con archivos de configuración: despliegues repetibles, cambios documentados, menos errores humanos |
| **Terraform** | El robot que lee la receta y arma la cocina | Herramienta de IaC con archivos declarativos (por ejemplo `main.tf`), muy usada en la nube |

Flujo de una petición: Usuario → Frontend → API → Backend → Respuesta. Si una pieza falla, toda la experiencia puede verse afectada.

### Conceptos de diagnóstico

- **Log.** Registro automático de lo que hace una app ("10:15:01 solicitud recibida"). Responde qué ocurrió, cuándo y con qué resultado. Una app sin logs es muy difícil de diagnosticar.
- **Excepción.** Una situación inesperada que impide continuar (un dato no existe, una configuración es incorrecta, un servicio externo no responde). Se registran solas para facilitar el diagnóstico.
- **Error 500 (Internal Server Error).** El servidor avisó "algo falló aquí adentro", pero no dice qué. No significa que el servidor esté apagado; casi siempre hay una excepción o configuración incorrecta detrás. Los códigos 4xx apuntan al cliente (frontend) y los 5xx al servidor (backend).
- **Variables de configuración.** Ajustes (URLs, credenciales, parámetros) que definen cómo se comporta la app sin tocar el código, para adaptarla a desarrollo, pruebas y producción.
- **Health Check.** Una revisión automática de si la app funciona. Una app puede estar encendida y aun así no funcionar bien.
- **CORS (Cross-Origin Resource Sharing).** El portero del navegador: decide qué sitios pueden pedir datos a otro. Un origen es protocolo + dominio + puerto, así que `https://miapp.com` y `https://api.miapp.com` son distintos aunque sean de la misma empresa. Si no está permitido, el navegador bloquea la respuesta.

