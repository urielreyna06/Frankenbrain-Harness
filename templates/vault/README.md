# Vault template (frankenbrain)

Plantilla pública del vault de Obsidian. Estructura y ejemplos, **sin notas
personales** (B19/M5, T3). El arranque la copia al crear un vault nuevo:

```bash
./bootstrap.sh   # crea el vault desde templates/vault/ si no existe
```

Taxonomía bloqueada (no agregar carpetas de primer nivel):

| Carpeta | Contenido |
|---|---|
| `00_System/` | Estado vivo, backlog, decision-log, contexto |
| `10_Specs/` | Contratos y especificaciones |
| `20_Checkpoints/` | Memoria de sesión fechada |
| `30_Skills/` | Skills y agents distribuibles |

La memoria personal (decision-log real, checkpoints reales, notas) vive en el
vault privado, no en esta plantilla.