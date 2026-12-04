"""Register Omni-Desktop-MCP with local AI clients.

Default is a dry run that only prints what would change. Pass --apply to write.
Every file that already exists is copied to ``<name>.bak-<timestamp>`` before it is modified,
and a config file that fails to parse is left untouched.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
import tomllib
from pathlib import Path

PKG_DIR = Path(__file__).resolve().parent
SERVER_KEY = "omni-desktop"
CODEX_SECTION = "mcp_servers.omni_desktop"
SKILL_NAME = "omni-desktop-control"
SKILL_SRC = PKG_DIR / "skill" / SKILL_NAME


def _source_checkout_root() -> Path | None:
    """Return the repo root when running from a source checkout (not from site-packages)."""
    root = PKG_DIR.parent
    return root if (root / "pyproject.toml").exists() else None


def server_entry() -> dict:
    entry: dict = {
        "command": sys.executable,
        "args": ["-m", "omni_desktop_mcp"],
        "env": {"PYTHONIOENCODING": "utf-8"},
    }
    root = _source_checkout_root()
    if root is not None:
        entry["env"]["PYTHONPATH"] = str(root)
    return entry


def _backup(path: Path) -> Path:
    bak = path.with_name(f"{path.name}.bak-{time.strftime('%Y%m%d_%H%M%S')}")
    shutil.copy2(path, bak)
    return bak


def plan_json(path: Path) -> tuple[str, dict | None]:
    """Return (status, new_data). Status: skip-no-client | invalid-json | unchanged | update."""
    if not path.parent.exists():
        return "skip-no-client", None
    data: dict = {}
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return "invalid-json", None
        if not isinstance(data, dict):
            return "invalid-json", None
    servers = data.setdefault("mcpServers", {})
    if not isinstance(servers, dict):
        return "invalid-json", None
    entry = server_entry()
    if servers.get(SERVER_KEY) == entry:
        return "unchanged", None
    servers[SERVER_KEY] = entry
    return "update", data


def plan_codex(path: Path) -> tuple[str, str | None]:
    if not path.exists():
        return "skip-no-client", None
    text = path.read_text(encoding="utf-8")
    try:
        parsed = tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        return "invalid-toml", None
    if "omni_desktop" in parsed.get("mcp_servers", {}):
        return "unchanged", None
    entry = server_entry()
    args = ", ".join(f"'{a}'" for a in entry["args"])
    block = (
        f"\n[{CODEX_SECTION}]\n"
        f"command = '{entry['command']}'\n"
        f"args = [{args}]\n"
        "startup_timeout_sec = 30\n"
        f"\n[{CODEX_SECTION}.env]\n"
        + "".join(f"{k} = '{v}'\n" for k, v in entry["env"].items())
    )
    new_text = text.rstrip() + "\n" + block
    try:
        tomllib.loads(new_text)
    except tomllib.TOMLDecodeError:
        return "invalid-toml", None
    return "update", new_text


def _link_or_copy(dest: Path) -> str:
    if dest.exists() or dest.is_symlink():
        return "exists"
    if _source_checkout_root() is not None:
        if os.name == "nt":
            res = subprocess.run(
                ["cmd", "/c", "mklink", "/J", str(dest), str(SKILL_SRC)],
                capture_output=True, text=True,
            )
            if res.returncode != 0:
                raise RuntimeError(res.stderr or res.stdout)
        else:
            dest.symlink_to(SKILL_SRC, target_is_directory=True)
        return "linked"
    shutil.copytree(SKILL_SRC, dest)
    return "copied"


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--apply", action="store_true", help="Write changes (default is a dry run).")
    p.add_argument(
        "--only",
        default="agy,codex,trae,skills",
        help="Comma-separated subset of: agy, codex, trae, skills (default: all).",
    )
    args = p.parse_args(argv)
    only = {s.strip() for s in args.only.split(",") if s.strip()}
    home = Path.home()
    appdata = Path(os.environ.get("APPDATA", home / "AppData" / "Roaming"))
    codex_home = Path(os.environ.get("CODEX_HOME", home / ".codex"))

    json_targets: list[tuple[str, Path]] = []
    if "agy" in only:
        json_targets.append(("agy mcp_config", home / ".gemini" / "config" / "mcp_config.json"))
        legacy_agy = home / ".gemini" / "antigravity" / "mcp_config.json"
        if legacy_agy.exists():
            json_targets.append(("agy legacy mcp_config", legacy_agy))
        legacy_settings = home / ".gemini" / "settings.json"
        if legacy_settings.exists():
            json_targets.append(("agy settings", legacy_settings))
    if "trae" in only:
        json_targets.append(("trae-cn mcp", appdata / "Trae CN" / "User" / "mcp.json"))

    mode = "APPLY" if args.apply else "DRY-RUN (nothing written; pass --apply to write)"
    print(f"[{mode}] server command: {server_entry()['command']} -m omni_desktop_mcp")
    failed = False

    for label, path in json_targets:
        status, data = plan_json(path)
        print(f"- {label}: {status}  {path}")
        if status in {"invalid-json"}:
            failed = True
        if status == "update" and args.apply:
            bak = _backup(path) if path.exists() else None
            path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            json.loads(path.read_text(encoding="utf-8"))
            print(f"    written; backup: {bak}")

    if "codex" in only:
        path = codex_home / "config.toml"
        status, new_text = plan_codex(path)
        print(f"- codex config: {status}  {path}")
        if status == "invalid-toml":
            failed = True
        if status == "update" and args.apply:
            bak = _backup(path)
            path.write_text(new_text, encoding="utf-8")
            print(f"    written; backup: {bak}")

    if "skills" in only:
        if not SKILL_SRC.exists():
            print(f"- skills: source missing at {SKILL_SRC}")
            failed = True
        else:
            for label, base in [
                ("dsh", home / ".dsh" / "skills"),
                ("codex", codex_home / "skills"),
                ("trae-cn", home / ".trae-cn" / "skills"),
            ]:
                dest = base / SKILL_NAME
                if not base.exists():
                    print(f"- skill/{label}: skip-no-client  {base}")
                elif args.apply:
                    print(f"- skill/{label}: {_link_or_copy(dest)}  {dest}")
                else:
                    print(f"- skill/{label}: {'exists' if dest.exists() else 'would install'}  {dest}")

    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
