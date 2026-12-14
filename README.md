<p align="center">
  <img src="assets/banner.svg" width="100%" alt="FrankenBrain Core — bridges Python para un vault de Obsidian auditable" />
</p>

<p align="center">
  <img src="https://img.shields.io/badge/Python-3.12-0b0f1a?style=flat-square&color=6d5dff" alt="Python 3.12">
  <img src="https://img.shields.io/badge/memoria-Obsidian-0b0f1a?style=flat-square&color=22d3ee" alt="Memoria en Obsidian">
  <img src="https://img.shields.io/badge/bridges-locales-0b0f1a?style=flat-square&color=a78bfa" alt="Bridges locales">
  <img src="https://img.shields.io/badge/vault-Git-0b0f1a?style=flat-square&color=22c55e" alt="Vault auditable con Git">
</p>

<p align="center">
  <em>Un repositorio. Una memoria. Cada cambio verificable.</em>
</p>

---

**FrankenBrain Core** conecta agentes de IA con un vault de Obsidian mediante
bridges Python. Las notas conservan el contexto; los bridges validan rutas y
operaciones; Git registra los cambios. El vault está incluido en `vault/`
dentro de este monorepo.

```text
agente → bridge Python → vault Obsidian → snapshot Git
```

## Qué contiene

| Componente | Función | Punto de entrada |
|-----------|---------|------------------|
| `src/` | Lectura, escritura validada, grafo, telemetría y handoff | `python -m src.<bridge>` |
| Aprendizajes | Captura automática de correcciones a una bandeja; promoción solo con el operador | `python -m src.learning_capture --list` |
| Tablero y cuota | Tablero `esbk-roadmap` (4 vistas) y cupo de agentes | [`docs/esbk-roadmap/README.md`](docs/esbk-roadmap/README.md), `bin/fbk quota` |
| `vault/` | Memoria Obsidian versionada en el monorepo | `VAULT_ROOT="$PWD/vault"` |
| `tests/` | Contratos y regresiones de los bridges | `pytest tests/ -q` |
| `docs/` | Guía operativa, comandos y decisiones técnicas | [`docs/GUIDE.md`](docs/GUIDE.md) |
| `AGENTS.md` | Reglas compartidas entre harnesses | [`AGENTS.md`](AGENTS.md) |
| `.frankenbrain/frankenbrain-workspace.yaml` | Ubicación del vault integrado y remoto del monorepo | [Descriptor](.frankenbrain/frankenbrain-workspace.yaml) |

`vault/` conserva la taxonomía `00_System/`, `10_Specs/`, `20_Checkpoints/`
y `30_Skills/`. El remoto histórico `frankenbrain-vault` está deprecado;
la publicación vigente va al monorepo `frankenbrain-core`.

## Instalar

Requiere Python **3.12 o superior** y Git. Obsidian sirve para navegar y editar
las notas visualmente; los bridges trabajan directamente con Markdown. Ollama
es opcional y sólo hace falta para el loop local de lectura.

```bash
git clone https://github.com/urielreyna06/frankenbrain-core.git
cd frankenbrain-core
export VAULT_ROOT="$PWD/vault"
./bootstrap.sh
```

`bootstrap.sh` crea `.venv`, instala dependencias, valida la estructura del
vault, construye el grafo y ejecuta tests, Black y `src.status`. También
instala los enlaces de skills y agentes del vault en el harness local. Revisa
sus destinos antes de ejecutarlo en una máquina compartida. Para otras rutas,
usa `VAULT_ROOT` o ajusta el [descriptor del workspace](.frankenbrain/frankenbrain-workspace.yaml).
Por defecto, el descriptor ya apunta a `vault/`.
La instalación del vault en Obsidian está en [`docs/setup.md`](docs/setup.md).
Para migrar el entorno de WSL a CachyOS, sigue [`docs/CACHYOS-RESUME.md`](docs/CACHYOS-RESUME.md).

Guías por plataforma: [Linux](docs/installation/linux.md),
[Windows nativo](docs/installation/windows.md),
[dependencias y matriz de compatibilidad](docs/installation/dependencies.md),
[migración de WSL a nativo](docs/migration/wsl-to-native.md) y
[solución de problemas](docs/troubleshooting.md).

<details>
<summary>Preparación manual del entorno Python</summary>

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.skills.example .env.skills
export VAULT_ROOT="$PWD/vault"
black --check src tests
pytest tests/ -q
```

`.env.skills` es local y está ignorado por Git. Edita sus rutas si las necesitas.
</details>

## Empezar por el flujo

| Necesitas… | Usa… |
|------------|------|
| Leer una nota | `python -m src.read_note 00_System/session-pack.md` |
| Buscar notas | `python -m src.vault_search "término"` |
| Escribir con validación de ruta | `python -m src.write_note 10_Specs/mi-nota.md --content "# Mi nota"` |
| Retomar una sesión | `session-pack` → `project-context` → último checkpoint |
| Crear un handoff | `python -m src.new_checkpoint`, luego `update_session_pack` |
| Auditar enlaces | `python -m src.vault_links` |
| Guardar el estado del vault integrado | Revisar y commitear los cambios de `vault/` desde la raíz del monorepo |

Todas las escrituras al vault deben pasar por los bridges. La
[guía](docs/GUIDE.md) explica sus flags, el orden de cierre y los contratos.

## Arquitectura

| Capa | Responsabilidad |
|------|-----------------|
| Agente o harness | Razona y propone una acción; lee `AGENTS.md` y el estado del vault |
| Core Python | Resuelve el vault, valida entradas y ejecuta operaciones deterministas |
| Vault Obsidian | Conserva specs, checkpoints, decisiones y estado vivo |
| Git | Audita código y memoria en una historia del monorepo |

`src/_vault.py` contiene la validación de rutas y el guard de checkpoints
compartido por los writers. Los deny rules de Claude Code pertenecen a ese
harness y tienen un alcance distinto. El diseño completo y el diagrama del
loop local están en [`AGENTS.md`](AGENTS.md).

## Bridge de Ollama

`src/ollama_bridge.py` permite consultar el vault con un modelo local mediante
herramientas de **solo lectura**. El modelo emite una llamada JSON por paso; el
bridge valida una lista cerrada de herramientas y registra telemetría. No
ejecuta comandos arbitrarios ni escribe notas.

```bash
ollama pull qwen3:1.7b
python -m src.ollama_bridge \
  --model qwen3:1.7b \
  --prompt "¿Qué notas conectan con vault-spec?" \
  --vault "$VAULT_ROOT" \
  --max-steps 5
```

Herramientas disponibles: `navi_query`, `read_note` y `navi_drift`. El
[manual de Ollama](docs/ollama-agent-manual.md) describe límites, códigos de
salida y ejemplos. La Fase 3 desatendida permanece cerrada por decisión; este
comando ejecuta una consulta supervisada.

## Seguridad

> [!WARNING]
> No añadas credenciales ni notas privadas al core. `.env`, `.env.skills` y
> otros archivos locales deben permanecer fuera de Git. Revisa también el
> historial antes de publicar una rama: borrar un secreto del árbol actual no
> lo elimina de commits anteriores.

`vault/` está versionado en el mismo remoto; revisa cada nota antes de
publicarla. El core incluye `src/secrets_gate.py` para revisar material staged.
La escritura de notas valida rutas y aplica el guard compartido; la
documentación de seguridad de un harness no sustituye estos controles.

## Desarrollo

```bash
source .venv/bin/activate
black --check src tests
pytest tests/ -q
python -m src.status
```

`./tasks.sh check` reúne Black y pytest. El estado operativo y el backlog
priorizado viven en el vault; [`SOUL.md`](SOUL.md) define los principios del
proyecto. Para una orientación más amplia, empieza en [`docs/GUIDE.md`](docs/GUIDE.md).

---

*Core local, memoria portable y evidencia antes de afirmar que algo terminó.*
