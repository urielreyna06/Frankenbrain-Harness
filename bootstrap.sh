#!/usr/bin/env bash
# Bootstrap del entorno de codigo con contrato de verificacion (B19/M3).
# Al terminar garantiza (y verifica, no "parece que anduvo"):
#   1. Python >= 3.12 + venv + dependencias instaladas.
#   2. Vault resuelto (--vault/VAULT_ROOT/descriptor) y validado.
#   3. bootstrap_vault corrio y valido la taxonomia.
#   4. vault_graph corrio y graph.json existe.
#   5. skills_install + agents_install corrieron (symlinks o already-correct).
#   6. pytest + black --check verdes.
#   7. python -m src.status -> 0 problemas.
# Ver SETUP.md para el detalle de cada paso y que hacer si algo falla.
set -e

cd "$(dirname "$0")"

echo "== version de python =="
if ! command -v python3 >/dev/null 2>&1; then
  echo "ERROR: no se encontro python3 en PATH." >&2
  exit 1
fi
if ! python3 -c 'import sys; sys.exit(0 if sys.version_info[:2] >= (3, 12) else 1)'; then
  echo "ERROR: se requiere Python >= 3.12, encontrado $(python3 --version 2>&1)." >&2
  echo "Instalalo (ej. pyenv install 3.12.0) y reintenta." >&2
  exit 1
fi
python3 --version

echo "== venv =="
if [ ! -d .venv ]; then
  python3 -m venv .venv
else
  echo ".venv ya existe, no se recrea."
fi

# shellcheck disable=SC1091
source .venv/bin/activate

echo "== dependencias =="
pip install -r requirements.txt

echo "== config local =="
if [ ! -f .env.skills ]; then
  cp .env.skills.example .env.skills
  echo "Copiado .env.skills.example -> .env.skills. Editalo con tus rutas reales."
else
  echo ".env.skills ya existe, no se sobreescribe."
fi

echo "== resolucion del vault =="
VAULT="$(python -c 'from src.vault_resolve import describe_resolution; print(describe_resolution().path)')"
echo "Vault: $VAULT"

if [ ! -d "$VAULT" ]; then
  echo "== creando vault desde templates/vault/ =="
  if [ ! -d templates/vault ]; then
    echo "ERROR: templates/vault/ no existe; no se puede crear el vault." >&2
    exit 1
  fi
  if ! mkdir -p "$VAULT"; then
    echo "ERROR: no se pudo crear $VAULT. Corrige el descriptor o exporta VAULT_ROOT." >&2
    exit 1
  fi
  cp -r templates/vault/. "$VAULT/"
  git -C "$VAULT" init -q
  echo "Vault creado en $VAULT desde templates/vault/."
fi

echo "== bootstrap_vault =="
python -m src.bootstrap_vault --vault "$VAULT"

echo "== vault_graph =="
python -m src.vault_graph --vault "$VAULT"

echo "== skills_install =="
python -m src.skills_install --vault "$VAULT"

echo "== agents_install =="
python -m src.agents_install --vault "$VAULT"

echo "== verificacion =="
python -V
pytest -q
black --check src tests

echo "== status =="
if ! python -m src.status; then
  echo "ERROR: src.status reporta problemas. Resuelvelos y reintenta." >&2
  exit 1
fi

cat <<'EOF'

Listo. Contrato de arranque verificado:
  1. Python >= 3.12 + venv + dependencias instaladas.
  2. Vault resuelto y validado (bootstrap_vault).
  3. graph.json indexado (vault_graph).
  4. skills + agents instalados (symlinks o already-correct).
  5. pytest + black --check verdes.
  6. src.status -> 0 problemas.

Opcional: ollama pull qwen3:1.7b, si vas a usar ollama_bridge.
EOF