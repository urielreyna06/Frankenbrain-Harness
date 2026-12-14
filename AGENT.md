# AGENT.md — usar Frankenbrain desde un agente externo

Cómo wirear los bridges de `src/` con tu propio agente (Claude Code,
OpenCode, o cualquier otro que pueda ejecutar comandos shell). No repite
`AGENTS.md` (contrato compartido entre herramientas, ya en la raíz) ni
`docs/GUIDE.md` (mapa completo) — esto es la vista mínima para alguien
nuevo que necesita hacer funcionar un agente hoy.

## 1. Principios

- **El vault es la única memoria durable.** Notas Markdown en
  `00_System/`, `10_Specs/`, `20_Checkpoints/`, `30_Skills/` — taxonomía
  fija, no se agregan carpetas de primer nivel.
- **Los bridges de `src/` son la frontera.** Todo acceso al vault pasa por
  ellos — nunca `Read`/`Write`/`Edit` directo del agente sobre archivos del
  vault. Los bridges son los únicos que aplican path-safety, no-clobber y
  el guard de concurrencia (`expect_head`, ver §4).
- **Git es la auditoría.** Código y vault versionado viven en el mismo
  monorepo. Un cambio hecho por un agente debe ser tan rastreable como uno
  hecho a mano.
- **Determinismo en los bridges, juicio en el agente.** Los bridges validan
  operaciones; `ollama_bridge` y `mi_orquestador` son transportes de modelos
  explícitos. El razonamiento del flujo interactivo vive en el agente.

## 2. Qué tools llamar

Todo bridge corre así, desde la raíz del repo de código (no desde el
vault):

```bash
cd /ruta/a/tu/checkout   # raíz del repo; p. ej. A:\dev\frankenbrain
python -m src.<bridge> --vault /ruta/a/tu/vault [args...]
```

(`frankenbrain-core` es solo el nombre del remoto, `urielreyna06/frankenbrain-core`;
un clon nuevo crea esa carpeta, pero este checkout local es `A:\dev\frankenbrain`.)

| Querés… | Bridge | Forma |
|---|---|---|
| Leer una nota | `read_note` | `read_note <path> [--summary]` |
| Listar notas | `list_notes` | `list_notes [subfolder] [--glob '*.md']` |
| Escribir/sobrescribir una nota | `write_note` | `write_note <path> [--content … \| stdin] [--force]` |
| Empezar una nota tipada | `new_note` | `new_note spec\|impl\|system "Title" [--force]` |
| Empezar el checkpoint de hoy | `new_checkpoint` | `new_checkpoint [--title] [--slug] [--date] [--force]` |
| Capturar una sesión a mano | `log_session` | `log_session <slug> [--content \| stdin] [--date] [--force]` |
| Convertir un transcript en checkpoint | `summarize_session` | `summarize_session <transcript.jsonl> [--slug] [--date]` |
| Buscar dónde está algo | `vault_search` | `vault_search "query" [--tag T] [--folder F]` |
| Ver lo tocado recientemente | `recent_notes` | `recent_notes [--limit N] [--folder F]` |
| Chequear `[[wikilinks]]` rotos | `vault_links` | `vault_links` |
| Reparar/validar la taxonomía | `bootstrap_vault` | `bootstrap_vault [--vault]` |
| Regenerar el índice de grafo | `vault_graph` | `vault_graph [--out PATH] [--max-nodes N]` |
| Consultas de grafo de solo lectura | `navi_query` | `navi_query neighbors\|path\|explain <args>` |
| Auditar desincronización grafo↔vault | `navi_drift` | `navi_drift` |
| Refrescar el estado vivo | `update_session_pack` | `update_session_pack --checkpoint <name> --test-count N [--snapshot]` |
| Guardar un snapshot del vault | `vault_git_snapshot` | `vault_git_snapshot [--message "msg"]` (limitado a `vault/` del monorepo) |
| Loop agéntico de solo lectura sobre Ollama | `ollama_bridge` | `ollama_bridge --model <name> --prompt "..." --vault <path>` |
| Registrar uso de un skill | `run_skill` | **solo Python, sin CLI:** `run_skill(skill_id, input_text, output_text, vault_root)` |
| Bloquear credenciales staged/trackeadas | `secrets_gate` | `secrets_gate [--staged\|--tracked] [--root PATH]` |
| Parsear los formatos estructurados trackeados | `format_validate` | `format_validate [--root PATH] [--paths ...]` |
| Ver como esta el entorno y que falta | `status` | `status [--vault PATH] [--root PATH]` |

**Empezá por `python -m src.status`.** Dice a qué vault apuntás y de dónde salió
esa ruta, si el grafo está fresco, cómo está el git del vault, y por cada cosa
rota **qué comando corregirla**. Solo diagnostica: nunca escribe ni repara.

El vault se resuelve en este orden: `--vault` → `VAULT_ROOT` → el default del
repo. Si la ruta no existe o no parece un vault, el error lo dice y nombra cuál
de esas tres fuentes la eligió.

`secrets_gate` cubre **todo** lo trackeado, `docs/` incluido, y reporta solo
ruta/línea/tipo: nunca el valor. Escanea la **versión del índice** (lo que git
commitearía), nunca el working tree: `--staged` revisa los archivos con cambios
staged y `--tracked` todos los trackeados. Un blob que no se puede leer, es
oversize o binario se declara como "skipped" y hace fallar el gate — no se
convierte en "0 findings". Para exceptuar una línea legítima (un fixture
de test), agregar el comentario `secrets-gate: allow` en esa misma línea —
queda visible en el diff para que un revisor pueda objetarla.

Tabla completa (39 módulos) en [`docs/GUIDE.md`](docs/GUIDE.md#3-the-bridges--what-is-built-and-its-job).

La columna "Forma" muestra solo el bridge y sus argumentos propios —
armá el comando completo anteponiendo `python -m src.` y agregando
`--vault`. Ejemplo concreto, no abstracto:

```bash
python -m src.read_note "00_System/README.md" --vault /ruta/a/tu/vault --summary
```

(`--vault` puede ir antes o después de los argumentos posicionales;
`argparse` no distingue el orden.)

## 3. Formato de input/output

- **Input:** siempre argumentos de línea de comandos o stdin (para
  contenido largo, ej. `write_note <path> --content -` lee de stdin). Nunca
  JSON de request — son CLIs simples, no un servidor.
- **Output de lectura** (`read_note`, `navi_query`, `navi_drift`, `list_notes`,
  `vault_search`): texto o JSON a stdout según el bridge. `navi_query`
  imprime JSON — la forma cambia por subcomando (verificado con corridas
  reales):
  - `neighbors` → lista JSON top-level (`[...]`).
  - `path` → objeto (`{"found": bool, "depth": int, "paths": [...], ...}`).
  - `explain` → objeto (`{"node": {...}, "relations": [...]}`).
  - `navi_drift` → objeto (`{"findings": [...]}`).
- **Output de escritura:** una línea de confirmación a stdout o un error
  explícito a stderr (`Error: ...`) con exit code distinto de 0. El verbo y
  el path varían por bridge — verificado leyendo cada uno, no asumido
  uniforme:
  - `write_note` → `Written: <path absoluto>`
  - `log_session` → `Written: <path relativo al vault>`
  - `new_note` / `new_checkpoint` → `Created: <path relativo al vault>`
  - `update_session_pack` → `Updated: <path>`
  - `vault_git_snapshot` → `Snapshot <hash>: N file(s) at <timestamp>`, o
    `Nothing to commit; vault already clean at <hash>` si no había cambios

  No hay output silencioso — si un bridge de escritura no imprime nada,
  algo falló antes de llegar ahí.
- **`ollama_bridge`** es distinto: imprime un único objeto JSON con el
  resultado completo del loop — `exit_code`, `reason`, `ok`, `read_only_ok`,
  `final_message`, `tokens`, `steps` (lista por paso: `tool`, `status`,
  `output_bytes`, `duration_ms`, `item_count`). Exit codes 0–8, tabla
  completa en [`docs/ollama-agent-manual.md`](docs/ollama-agent-manual.md#exit-codes).

## 4. `expect_head` y guardrails

- **No-clobber por defecto.** Todo bridge de escritura rechaza sobrescribir
  una nota existente salvo `--force`.
- **`expect_head`** (opt-in, hoy expuesto en `ollama_bridge`,
  `kaizen_session_runner`, `update_session_pack`): asegura "escribí esto
  contra la revisión X del vault". Si el HEAD del vault cambió desde que se
  leyó, o el archivo destino tiene cambios locales sin commitear, el bridge
  rechaza con `VaultMovedError` en vez de pisar algo — no hay merge
  automático. La respuesta correcta es releer el estado actual y regenerar
  la propuesta, no reintentar ciegamente.
- **Checkpoints son inmutables una vez commiteados.** Cualquier intento de
  reescribir un archivo dentro de `20_Checkpoints/` que ya esté en el
  historial de git falla (`reason: checkpoint_immutable`,
  `requires_human_review: true`). La forma correcta de corregir un
  checkpoint viejo es escribir uno nuevo que lo supere, nunca editarlo.
- **Path-escape bloqueado.** Ningún bridge deja escribir fuera de la raíz
  del vault, ni siquiera con `../` — `src/_vault.py::resolve_note` lo
  verifica antes de tocar disco.
- **Si tu agente corre bajo un harness con permisos propios** (ej. OpenCode
  `.opencode/agent/*.md`), la convención de este proyecto es el gate
  READ / PROPOSE / APPLY: lectura siempre permitida, propuesta de cambio
  mostrada y aprobada antes de escribir, y **el harness nunca escribe el
  vault directamente** — solo el bridge autorizado puede. El harness es la
  segunda línea de defensa; los bridges de `src/` son la primera. Ver
  [`docs/opencode-guardrails.md`](docs/opencode-guardrails.md) para el
  ejemplo completo (incluye qué NO es expresable en permisos de harness y
  por qué el bridge sigue siendo necesario incluso con harness configurado).

## 5. Reglas de trabajo

- **No escribir sin validación.** Un agente que propone un cambio al vault
  debe mostrar el diff/contenido antes de invocar el bridge de escritura —
  la fase PROPOSE existe para eso. No encadenar lectura → escritura sin un
  punto de confirmación en el medio.
- **No hacer merge automático.** Un `VaultMovedError` (§4) se resuelve
  releyendo y regenerando, nunca reintentando con `--force` a ciegas. Un
  conflicto real de git en el vault se resuelve a mano, igual que en
  código.
- **Etiquetar FACT / INFERENCIA / RECOMENDACIÓN.** Convención en uso real
  en `00_System/decision-log.md` de este proyecto: FACT es lo verificado
  (por CLI directo, por test, por lectura de código) — nunca una
  afirmación del agente sin evidencia; INFERENCIA es lo que se deduce de
  esos hechos; RECOMENDACIÓN es la acción sugerida, separada de ambas. Un
  agente que reporta resultados a este proyecto debería seguir el mismo
  formato — mezclar las tres cosas en una sola frase es la forma más común
  en que una afirmación no verificada termina tratada como un hecho.
  (Nota: `10_Specs/spec-decision-log.md`, el spec formal, describe un
  formato `Rationale:`/`Status:` más simple — la práctica real en el
  archivo ya usa FACT/INFERENCIA/RECOMENDACIÓN. Drift documentado acá, no
  oculto; no corregido en esta sesión porque no era el alcance pedido.)
- **No commitear sin que el agente lo diga explícitamente.** Ni el repo de
  código ni el del vault se commitean automáticamente por defecto — la
  regla operativa de este proyecto es "sólo commitear cuando se pide
  explícitamente" salvo que el propio flujo de trabajo (ej. cerrar una
  sesión) ya lo tenga como paso estándar y documentado.

## 6. Logs y telemetría

- **Path:** ninguno por defecto. Se activa con `--telemetry-path
  <archivo.jsonl>` (la mayoría de los bridges) o la variable de entorno
  `FB_TELEMETRY_PATH` (fallback, no todos los bridges la consultan — ver
  [`SETUP.md`](SETUP.md#4-variables-de-entorno) para la lista exacta).
- **No apuntar telemetría a carpetas canónicas del vault** (`00_System/`,
  `10_Specs/`, `20_Checkpoints/`, `30_Skills/`) — usar un path de trabajo
  fuera del vault, ej. `/tmp/frankenbrain_telemetry.jsonl`.
- **Formato:** una línea JSON por evento, envelope canónico
  (`schema_version`, `event_type`, `timestamp` ISO con microsegundos,
  `session_id`, `run_id`, `result.status`, `payload`). El contenido nunca
  viaja completo — solo `content_sha256` y metadata (tool, step, exit_code,
  duration_ms, bytes). Parsear con `src.telemetry.parse_events(path)`, no a
  mano.
- **Rotación: no existe.** Verificado — no hay lógica de tamaño máximo ni
  rotación en `src/telemetry.py`. El archivo crece indefinidamente mientras
  se le siga apuntando; rotarlo (por tamaño, por fecha) es responsabilidad
  de quien lo usa, hoy sin tooling del repo para eso.

## 7. Fase 3 — deshabilitada

`src/scheduler.py` (autonomía multi-tarea con presupuesto y gates de
plausibilidad de contenido) existe, está implementado y testeado, pero
**no está wireado a ningún disparador desatendido**. Se invoca a mano,
tarea por tarea, con supervisión. No hay instrucciones de autonomía
desatendida en este documento a propósito — consulta su estado actual en
`00_System/backlog.md` del vault y no cambia por replicar el repo en
otra máquina.
