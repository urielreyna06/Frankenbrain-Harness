# Caso del checkout lento

> Copia literal de `docs/estudio-observabilidad.md` l.108-117. No parafrasear; si el documento cambia, volver a copiar (ver `observability-study`, sección actualizar documento).

### Servicios y trazas: el caso del checkout lento

Dynatrace detecta los servicios solos al instalar OneAgent, los agrupa por tecnología (Java, .NET, Node.js, Go) y les da a cada uno su historial de rendimiento. Se conectan entre sí y forman el mapa de dependencias real.

Ejemplo de la sesión: el tiempo de respuesta del checkout sube de 400 ms a 2.1 s. Así se resuelve en minutos, sin adivinar:

1. **Alerta.** Dynatrace avisa que el checkout se puso lento.
2. **Service flow.** Abres el flujo y ves que payments-service concentra el salto de latencia.
3. **PurePath.** Inspeccionas una traza concreta: la llamada a payments-db tarda 1.6 s.
4. **Causa raíz.** Una consulta SQL sin índice. (Un índice es como el índice de un libro: sin él, la base de datos lee todas las páginas para encontrar un dato.)

