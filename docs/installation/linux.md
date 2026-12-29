# Instalación en Linux nativo (incluye CachyOS)

Verificado: suite completa en Linux **2353 passed / 3 skipped** (2026-11-07).
Ese resultado se obtuvo en el entorno de desarrollo actual (kernel WSL2);
Linux nativo sobre hardware propio, incluida CachyOS, **no está verificado**
desde esta documentación. Para CachyOS sigue además
[../CACHYOS-RESUME.md](../CACHYOS-RESUME.md) (rama vigente y traslado).
Instrucciones base: [../../SETUP.md](../../SETUP.md) y
[../../README.md](../../README.md).

## Requisitos

Python >= 3.12, Git, bash. Opcionales y CLIs externos:
[dependencies.md](dependencies.md).

CachyOS/Arch (documentado, no verificado): `sudo pacman -S python git`.

## Instalar

```bash
git clone https://github.com/urielreyna06/Frankenbrain-Harness.git ~/dev/frankenbrain
cd ~/dev/frankenbrain
export VAULT_ROOT="$PWD/vault"
./bootstrap.sh
```

`bootstrap.sh` comprueba Python >= 3.12, crea `.venv`, instala
`requirements.txt`, valida el vault, genera el grafo, instala enlaces de
skills/agentes (symlinks; inspecciónalos antes con `--dry-run`, ver SETUP.md)
y ejecuta pytest, Black y `src.status`.

## Verificar

```bash
bin/fbk status
bin/fbk read_note 00_System/README.md
.venv/bin/black --check src tests
.venv/bin/python -m pytest tests/ -q
```

Desde otra carpeta usa la ruta completa a `bin/fbk`; overrides:
`FRANKENBRAIN_CORE` y `FRANKENBRAIN_PYTHON`.

## Solo Linux

Los scripts de autopilot siguen siendo solo para Linux (bash). `bin/fbk-work`,
`bin/fbk-delegate` y `bin/frankenbrain-codex` ya tienen versión Windows
(`.ps1`/`.cmd`), y `hooks/stuck-shells.py` soporta Windows nativo vía
`Get-CimInstance Win32_Process` (mantiene `/proc` en Linux).
