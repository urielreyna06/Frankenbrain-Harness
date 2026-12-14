# SETUP — instalar Frankenbrain en Linux

El código y el vault versionado están en el mismo repositorio. Para el traslado a CachyOS y la rama de trabajo, sigue [CACHYOS-RESUME.md](docs/CACHYOS-RESUME.md). Para abrir el vault en Obsidian, ver [docs/setup.md](docs/setup.md).

## Requisitos

Python >= 3.12 (`bootstrap.sh` lo comprueba), Git y las dependencias de `requirements.txt`. Entre ellas hay paquetes de runtime (`openai`, `PyYAML`) además de Black y pytest. Ollama y Obsidian son opcionales para el funcionamiento de los bridges.

## Instalar

```bash
git clone https://github.com/urielreyna06/frankenbrain-core.git
cd frankenbrain-core
./bootstrap.sh
```

`bootstrap.sh` crea `.venv`, instala `requirements.txt`, prepara `.env.skills` si no existe, resuelve `vault/`, valida la taxonomía, genera el índice de grafo, instala enlaces de skills/agentes y ejecuta pytest, Black y `src.status`. Sus acciones de instalación de harness pueden inspeccionarse primero con `bin/fbk skills_install --vault "$PWD/vault" --dry-run` y `bin/fbk agents_install --vault "$PWD/vault" --dry-run`.

La configuración del vault procede, en orden, de `--vault`, `VAULT_ROOT` y `.frankenbrain/frankenbrain-workspace.yaml`. El descriptor declara `repos.vault.local_path: vault`, relativo a la raíz del checkout. `src/workspace.py` sólo usa el fallback heredado `/mnt/a/Obsidian/LLM_Workspace` si la ruta declarada no parece un vault. No edites `src/_vault.py` para cambiar de vault. `.env.skills` no se carga automáticamente como variables de entorno.

```bash
bin/fbk status
bin/fbk read_note 00_System/session-pack.md
.venv/bin/black --check src tests
python3 -m pytest -q
```

## Gate local pre-push

El CI es local: el repo es privado y los minutos de GitHub Actions son facturables. `githooks/pre-push` ejecuta `python -m src.local_ci --fast` (usa `$FRANKENBRAIN_PYTHON`, si no `.venv`, si no `python3`/`python`) y bloquea el push si falla. Actívalo una vez por clone (config local, no global):

```bash
git config core.hooksPath githooks
```

Escape consciente: `git push --no-verify`. El workflow `.github/workflows/ci.yml` es solo manual (`workflow_dispatch`; input `windows` opcional, por defecto false). En Windows, Git usa su propio Git Bash para los hooks.

Desde otra carpeta, llama a `/ruta/al/checkout/bin/fbk`; su `--help` muestra los overrides `FRANKENBRAIN_CORE` y `FRANKENBRAIN_PYTHON`. Para el inventario de bridges y sus argumentos, usa `bin/fbk --help` y `bin/fbk <bridge> --help`.
