# Trampas de configuración (documento de estudio)

> Copia literal de `docs/estudio-observabilidad.md` l.183-183 l.274-274 l.265-266. No parafrasear; si el documento cambia, volver a copiar (ver `observability-study`, sección actualizar documento).

- **Variables de configuración.** Ajustes (URLs, credenciales, parámetros) que definen cómo se comporta la app sin tocar el código, para adaptarla a desarrollo, pruebas y producción.

- **URL mal configurada.** En apps web la URL se incrusta al compilar, así que cambiar un App Setting no basta: hay que editar, reconstruir y redesplegar el frontend.

| Variable de entorno | La app arranca pero un servicio no se inicializa | "Required setting '...' not found" | exceptions, App settings y `main.tf` |
| URL mal configurada | El frontend carga con datos vacíos | Network: host inexistente o error de DNS; el backend no recibe requests | DevTools · Network |

