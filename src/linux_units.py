"""Install the systemd user units that replace the Windows-only FBK tasks.

Twins of ``bin/fbk-lane-register.ps1``, ``bin/esbk-roadmap-ensure.ps1`` and the
"FBK Harness Sync" task. Deterministic jobs stay in ``src.scheduled_jobs``.

The lanes and the mirror sync must run on one machine only, so ``install``
writes their units but does not enable them unless the operator passes
``--windows-disabled``.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from src.scheduled_jobs import _unit_dir

ROOT = Path(__file__).resolve().parents[1]


@dataclass(frozen=True)
class Unit:
    """``calendar`` is None for a long-running service; ``gated`` units need
    the operator to confirm that Windows no longer runs them."""

    bridge: str
    args: str
    calendar: str | None
    gated: bool


UNITS: dict[str, Unit] = {
    "esbk-roadmap": Unit("esbk_roadmap", "--port 8765", None, False),
    "lane-learning": Unit("lane_runner", "--mode learning", "*-*-* 21:30:00", True),
    "lane-repair": Unit("lane_runner", "--mode repair", "Mon *-*-* 09:30:00", True),
    "harness-sync": Unit("harness_sync_auto", "", "*-*-* 00/2:00:00", True),
}


def available(root: Path = ROOT) -> dict[str, Unit]:
    """Units whose bridge exists; the public mirror has no publisher."""
    return {
        name: unit
        for name, unit in UNITS.items()
        if (root / "src" / f"{unit.bridge}.py").is_file()
    }


def render(name: str, root: Path = ROOT) -> dict[str, str]:
    """Unit file name -> content. ``%`` is a systemd specifier."""
    unit = UNITS[name]
    if re.search(r'["\\$\s]', root.as_posix().replace(" ", "")):
        raise ValueError(f"checkout path not supported by systemd units: {root}")
    path = root.as_posix().replace("%", "%%")
    command = f'"{path}/bin/fbk" {unit.bridge} {unit.args}'.rstrip()
    # Orca exposes its CLI through a shim directory that systemd does not know.
    # Never fall back to `orca`: on Linux that is the GNOME screen reader.
    common = f"""WorkingDirectory={path}
Environment=PATH=%h/.local/bin:%h/.config/orca/linux-orca-cli-shim:/usr/local/bin:/usr/bin:/bin
Environment=ORCA_CLI_COMMAND=orca-ide
ExecStart={command}
"""
    service = f"fbk-{name}.service"
    if unit.calendar is None:
        # Restart= only sees a dead process; the check replaces one that is
        # alive but no longer answers, like bin/esbk-roadmap-ensure.ps1.
        probe = "/usr/bin/curl -fsS -o /dev/null --max-time 10 http://127.0.0.1:8765/"
        return {
            service: f"""[Unit]
Description=FBK {name}

[Service]
Type=simple
{common}Restart=on-failure
RestartSec=10

[Install]
WantedBy=default.target
""",
            f"fbk-{name}-check.service": f"""[Unit]
Description=FBK {name} health check

[Service]
Type=oneshot
ExecStart=/bin/sh -c '{probe} || /usr/bin/systemctl --user restart {service}'
TimeoutStartSec=120
""",
            f"fbk-{name}-check.timer": f"""[Unit]
Description=FBK {name} health check timer

[Timer]
OnCalendar=hourly
RandomizedDelaySec=2min

[Install]
WantedBy=timers.target
""",
        }
    return {
        service: f"""[Unit]
Description=FBK {name}

[Service]
Type=oneshot
{common}TimeoutStartSec=70min
""",
        f"fbk-{name}.timer": f"""[Unit]
Description=FBK {name} timer

[Timer]
OnCalendar={unit.calendar}
Persistent=true
RandomizedDelaySec=5min

[Install]
WantedBy=timers.target
""",
    }


def install(names: list[str], *, dry_run: bool, windows_disabled: bool) -> None:
    """Write the units, enable the ones allowed and switch the held ones off."""
    systemctl = ["systemctl", "--user"]
    enable: list[str] = []
    disable: list[str] = []
    rendered = {name: render(name) for name in names}
    for name, files in rendered.items():
        installable = [file for file, text in files.items() if "[Install]" in text]
        if UNITS[name].gated and not windows_disabled:
            print(f"{name}: sin activar (falta --windows-disabled)")
            disable += [f for f in installable if (_unit_dir() / f).exists()]
        else:
            enable += installable
    if not dry_run and disable:
        # All held timers go off before any write can fail and leave one running.
        subprocess.run(
            [*systemctl, "disable", "--now", *disable], check=True, timeout=60
        )
    for files in rendered.values():
        for filename, text in files.items():
            target = _unit_dir() / filename
            if dry_run:
                print(f"# {target}\n{text}")
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8", newline="\n")
    if dry_run:
        return
    subprocess.run([*systemctl, "daemon-reload"], check=True, timeout=60)
    for file in enable:
        subprocess.run([*systemctl, "enable", "--now", file], check=True, timeout=60)
        print(f"activado: {file}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    setup = commands.add_parser("install", help="Write (and enable) user units.")
    setup.add_argument("names", nargs="+", choices=sorted(available()))
    setup.add_argument("--dry-run", action="store_true")
    setup.add_argument(
        "--windows-disabled",
        action="store_true",
        help="Operator confirms the FBK tasks are disabled on Windows.",
    )
    args = parser.parse_args(argv)
    if not args.dry_run and not sys.platform.startswith("linux"):
        print("linux_units: solo para Linux", file=sys.stderr)
        return 1
    try:
        install(
            args.names, dry_run=args.dry_run, windows_disabled=args.windows_disabled
        )
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print(f"no se pudo instalar: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
