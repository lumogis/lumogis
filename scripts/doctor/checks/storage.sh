#!/usr/bin/env bash
# Lumogis doctor — storage category (LUM-199). Prints TSV rows; always exits 0.
set -euo pipefail
ROOT="${LUMOGIS_REPO_ROOT:?}"
export ROOT BACKUP_DIR="${BACKUP_DIR:-}"
DOCTOR_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export DOCTOR_DIR

exec python3 - <<'PY'
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(os.environ["ROOT"])
KEY = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def read_dotenv(path: Path) -> dict[str, str]:
    if not path.is_file():
        return {}
    raw = path.read_text(encoding="utf-8", errors="replace")
    if raw.startswith("\ufeff"):
        raw = raw[1:]
    out: dict[str, str] = {}
    for line in raw.splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        if s.startswith("export "):
            s = s[7:].lstrip()
        if "=" not in s:
            continue
        k, v = s.split("=", 1)
        k = k.strip()
        if not KEY.match(k):
            continue
        out[k] = v.strip()
    return out


def row(category: str, name: str, status: str, message: str, remediation: str) -> None:
    def clean(s: str) -> str:
        return s.replace("\t", " ").replace("\n", " ").replace("\r", " ")

    print(f"{category}\t{name}\t{status}\t{clean(message)}\t{clean(remediation)}")


def row7(
    category: str,
    name: str,
    status: str,
    message: str,
    remediation: str,
    fix_kind: str,
    fix_target: dict,
) -> None:
    def clean(s: str) -> str:
        return s.replace("\t", " ").replace("\n", " ").replace("\r", " ")

    tgt = json.dumps(fix_target, separators=(",", ":"), ensure_ascii=False)
    if "\t" in tgt:
        tgt = json.dumps(fix_target, ensure_ascii=True)
    print(f"{category}\t{name}\t{status}\t{clean(message)}\t{clean(remediation)}\t{fix_kind}\t{tgt}")


def _compose_orchestrator() -> dict | None:
    """The orchestrator service from the cached `docker compose config` (LUM-970)."""
    cache = os.environ.get("DOCTOR_CONFIG_CACHE", "")
    if os.environ.get("DOCTOR_CONFIG_EC", "1") != "0" or not cache:
        return None
    try:
        cfg = json.loads(Path(cache).read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError):
        return None
    svc = (cfg.get("services") or {}).get("orchestrator") if isinstance(cfg, dict) else None
    return svc if isinstance(svc, dict) else None


def _marks_from_db(dot: dict[str, str]) -> dict[str, str] | None:
    """folder_id -> mark_id from Postgres, or None when it cannot be read."""
    user = dot.get("POSTGRES_USER") or os.environ.get("POSTGRES_USER") or "lumogis"
    db = dot.get("POSTGRES_DB") or os.environ.get("POSTGRES_DB") or "lumogis"
    try:
        proc = subprocess.run(
            [
                "timeout", "20s", "docker", "compose", "exec", "-T", "postgres",
                "psql", "-U", user, "-d", db, "-tAc",
                "SELECT folder_id || ' ' || mark_id FROM data_folder_marks",
            ],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            timeout=25,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    marks: dict[str, str] = {}
    for line in proc.stdout.splitlines():
        parts = line.split()
        if len(parts) == 2:
            marks[parts[0]] = parts[1].lower()
    return marks


def data_folder_rows(dot: dict[str, str]) -> None:
    """One `data-folder:<id>` row per Lumogis data folder (LUM-970).

    Never imports the orchestrator (ADR 061): the folder list and the marker name
    come from scripts/doctor/data-folders.json, which a test keeps equal to
    services/data_folders.py.
    """
    try:
        spec = json.loads((Path(os.environ["DOCTOR_DIR"]) / "data-folders.json").read_text("utf-8"))
    except (OSError, ValueError):
        row("storage", "data-folders", "skipped", "data-folders.json not readable", "")
        return
    marker_name = spec["marker"]
    orch = _compose_orchestrator()
    env: dict[str, str] = {}
    binds: list[tuple[str, str]] = []
    if orch is not None:
        raw_env = orch.get("environment") or {}
        if isinstance(raw_env, list):
            raw_env = dict(e.split("=", 1) for e in raw_env if isinstance(e, str) and "=" in e)
        env = {str(k): str(v) for k, v in raw_env.items()} if isinstance(raw_env, dict) else {}
        for vol in orch.get("volumes") or []:
            if isinstance(vol, dict) and vol.get("type") == "bind":
                binds.append((str(vol.get("target", "")).rstrip("/"), str(vol.get("source", ""))))
    if orch is None or not orch.get("volumes"):
        row("storage", "data-folders", "skipped",
            "compose config lists no orchestrator volumes; data folders not checked", "")
        return

    ws = env.get("WORKSPACE_PATH") or "/workspace"
    paths: dict[str, str] = {}
    for f in spec["folders"]:
        value = env.get(f["env"]) if f["env"] else None
        if f["id"] == "captures" and not value and env.get("LUMOGIS_DATA_DIR"):
            value = str(Path(env["LUMOGIS_DATA_DIR"]) / "captures")
        if f["id"] == "workspace":
            value = ws
        elif not value:
            value = f["default"] if f["id"] == "backups" else str(Path(ws) / Path(f["default"]).name)
        if f["id"] == "inbox" and not Path(value).is_absolute():
            value = str(Path(ws) / value)  # Core resolves a relative inbox against the workspace
        paths[f["id"]] = str(Path(value))

    marks = _marks_from_db(dot)
    claimed: set[str] = set()
    for f in spec["folders"]:
        fid, label, cpath = f["id"], f["label"], paths[f["id"]]
        if cpath in claimed:
            continue  # two ids on one path share one marker (the earlier id owns it)
        claimed.add(cpath)
        if f.get("only_outside") and Path(cpath).is_relative_to(paths[f["only_outside"]]):
            continue
        name = f"data-folder:{fid}"
        best = None
        for target, source in binds:
            if (cpath == target or cpath.startswith(target + "/")) and (
                best is None or len(target) > len(best[0])
            ):
                best = (target, source)
        if best is None:
            row(
                "storage", name, "warn",
                f"{label} ({cpath}) is not on a host folder; it is lost when the container is recreated",
                f"Mount it: set {f['host_env']} in .env",
            )
            continue
        host = Path(best[1]) / cpath[len(best[0]):].lstrip("/")
        try:
            marker = json.loads((host / marker_name).read_text(encoding="utf-8"))
            marker_id = str(marker.get("mark_id", "")).lower() or None
            marker_folder = marker.get("folder")
        except (OSError, ValueError, AttributeError):
            marker_id = None
            marker_folder = None
        mark_id = None if marks is None else marks.get(fid)
        if marks is None:
            if marker_id is None:
                row("storage", name, "warn", f"{label}: no marker file in {host}; cannot confirm without the database",
                    "Start the stack, then run make doctor again")
            else:
                row("storage", name, "ok", f"{label}: marker found in {host} (database not checked)", "")
        elif mark_id is None and marker_id is None:
            row("storage", name, "skipped", f"{label}: not marked yet; Core marks it at the next start", "")
        elif mark_id is not None and marker_id == mark_id:
            row("storage", name, "ok", f"{label}: marker matches the database ({host})", "")
        elif fid == "backups" and marker_id is not None and marker_folder == "backups":
            row("storage", name, "ok", f"{label}: another marker; Core adopts it at the next start", "")
        elif fid == "backups" and any((host / "snapshots").glob("*/manifest.json")):
            # Core re-marks a backups folder that holds snapshots (LUM-970 backups exception).
            row("storage", name, "ok", f"{label}: no marker, but it holds backups; Core re-marks it at the next start", "")
        elif marker_id is None:
            row("storage", name, "error",
                f"{label}: marked, but {marker_name} is missing in {host}. Core will refuse to start",
                f"Mount the right folder ({f['host_env']}), or set LUMOGIS_MOUNT_CHECK_RESET={fid} for one start if it is fresh on purpose")
        else:
            row("storage", name, "error",
                f"{label}: {marker_name} in {host} belongs to a different Lumogis database. Core will refuse to start",
                f"Finish the restore, or set LUMOGIS_MOUNT_CHECK_RESET={fid} for one start")


def main() -> int:
    # Docker root free space (best-effort paths)
    candidates = [Path("/var/lib/docker"), ROOT]
    chosen = None
    for p in candidates:
        if p.exists():
            chosen = p
            break
    if chosen is None:
        row("storage", "docker-root", "skipped", "No docker data path found to df", "")
    else:
        try:
            proc = subprocess.run(
                ["df", "-Pk", str(chosen)],
                capture_output=True,
                text=True,
                timeout=10,
            )
            if proc.returncode == 0:
                lines = [ln for ln in proc.stdout.splitlines() if ln.strip()]
                tail = lines[-1] if lines else ""
                row("storage", "docker-root", "ok", f"df {chosen}: {tail}", "")
            else:
                row("storage", "docker-root", "warn", "df failed for docker path", "")
        except (OSError, subprocess.TimeoutExpired) as exc:
            row("storage", "docker-root", "warn", f"df error: {type(exc).__name__}", "")

    dot = read_dotenv(ROOT / ".env")
    backup = (
        dot.get("BACKUP_HOST_DIR")
        or dot.get("BACKUP_DIR")
        or os.environ.get("BACKUP_HOST_DIR")
        or os.environ.get("BACKUP_DIR", "")
        or ""
    ).strip()
    if not backup:
        row(
            "storage",
            "BACKUP_HOST_DIR",
            "skipped",
            "BACKUP_HOST_DIR not set",
            "Set BACKUP_HOST_DIR in .env if you want backup directory freshness checked.",
        )
    else:
        expanded = os.path.expandvars(os.path.expanduser(backup))
        p = Path(expanded)
        try:
            rp = str(p.resolve())
        except OSError as exc:
            row("storage", "BACKUP_HOST_DIR", "warn", f"Cannot resolve BACKUP_HOST_DIR: {exc}", "")
        else:
            if not p.is_dir():
                row7(
                    "storage",
                    "BACKUP_HOST_DIR",
                    "warn",
                    "BACKUP_HOST_DIR is not a directory",
                    "Create the directory or fix BACKUP_HOST_DIR in .env",
                    "mkdir_backup_dir",
                    {"path": rp},
                )
            else:
                snap_root = p / "snapshots"
                mtime_source = p
                msg = f"BACKUP_HOST_DIR exists (dir mtime age seconds ~ "
                if snap_root.is_dir():
                    manifests = sorted(
                        snap_root.glob("*/manifest.json"),
                        key=lambda m: m.stat().st_mtime,
                        reverse=True,
                    )
                    if manifests:
                        mtime_source = manifests[0]
                        msg = (
                            f"Latest DR manifest {manifests[0].parent.name} "
                            f"(mtime age seconds ~ "
                        )
                try:
                    m = mtime_source.stat().st_mtime
                    age = datetime.now(timezone.utc).timestamp() - m
                    row(
                        "storage",
                        "BACKUP_HOST_DIR",
                        "ok",
                        f"{msg}{int(age)})",
                        "",
                    )
                except OSError as exc:
                    row("storage", "BACKUP_HOST_DIR", "warn", f"Cannot stat BACKUP_HOST_DIR: {exc}", "")

    data_folder_rows(dot)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
PY
