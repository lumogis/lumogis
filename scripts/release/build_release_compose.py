#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Generate the files a household installs Lumogis from (LUM-980).

A user downloads ``docker-compose.yml`` and ``example.env`` from a
GitHub Release and runs ``docker compose up -d``: nothing is built, nothing is
read from a source checkout. This script derives that compose file from the
repo's ``docker-compose.yml`` (which builds, for developers and CI):

* every Lumogis service loses ``build:`` / ``pull_policy:`` and pulls
  ``ghcr.io/lumogis/<image>:${LUMOGIS_VERSION:-release}``;
* profile-only services (LibreChat, MongoDB) are dropped, except the knowledge
  graph (LUM-989): FalkorDB and ``lumogis-graph``, merged in from the two
  overlays under a ``graph`` profile, so they do not run until Admin → Knowledge
  graph (or ``COMPOSE_PROFILES=graph``) switches them on;
* the speech-to-text sidecar (LUM-995): ``lumogis-stt``, read from
  ``docker-compose.stt.yml`` and placed under an ``stt`` profile that the Release
  ``example.env`` turns on (``COMPOSE_PROFILES=stt``);
* the text cleaner (LUM-1124): ``lumogis-cleaner``, read from
  ``docker-compose.cleaner.yml`` and placed under a ``cleaner`` profile;
* three development mounts whose files are baked into the images are dropped
  (``init.sql``, the ``Caddyfile`` and ``preflight.sh``), and any other mount
  that points into the checkout is an error;
* stack-control gets ``HOST_PROJECT_DIR`` plus the same-path mount it needs, so
  restarts from Settings recreate containers with the host folder. The folder is
  ``${LUMOGIS_HOST_DIR:-${PWD}}``: on Windows the setup script writes the path as
  the Docker engine sees it into ``.env``;
* a header carries the install / update commands, the release and a fingerprint
  of the file (the orchestrator compares it at start-up and warns when the
  user's copy is out of date).

Usage:
  build_release_compose.py [--compose PATH] [--example-env PATH] [--out DIR]
                           [--update-manifest PATH] [--version X.Y.Z] [--check]
                           [--fingerprint-only]

``--out`` receives five files: docker-compose.yml, example.env,
docker-compose.gpu.yml (the optional NVIDIA graphics card file, copied from the
repo under a two-line header), install.ps1 (the Windows setup script, copied from
scripts/install/) and update-manifest.json (the in-app update contract, from
scripts/release/update-manifest.yml; it is not part of SHA256SUMS).

Exit codes: 0 ok; 1 a contract violation (each printed as ``release-compose: …``);
2 usage or IO error. Output is deterministic (input order, no timestamps).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import sys
from pathlib import Path
from urllib.parse import urlsplit

import yaml

ROOT = Path(__file__).resolve().parents[2]

# Service name in docker-compose.yml -> published image name.
IMAGES: dict[str, str] = {
    "orchestrator": "lumogis-orchestrator",
    "lumogis-web": "lumogis-web",
    "stack-control": "lumogis-stack-control",
    "backup": "lumogis-backup",
    "caddy": "lumogis-caddy",
    "lumogis-graph": "lumogis-graph",
    "lumogis-cleaner": "lumogis-cleaner",
}
# The optional components a Release file carries, each switched on with its own
# Compose profile: ``graph`` (LUM-989; off until Admin turns it on) and ``stt``
# (LUM-995; on in the Release ``example.env``). A future optional component joins
# this set deliberately, with its own rule in check().
RELEASE_PROFILES = frozenset({"graph", "stt", "websearch", "cleaner"})
GRAPH_PROFILE = "graph"
GRAPH_SERVICES = ("falkordb", "lumogis-graph")
GRAPH_OVERLAYS = ("docker-compose.falkordb.yml", "docker-compose.graph.yml")
STT_PROFILE = "stt"
STT_SERVICE = "lumogis-stt"
STT_OVERLAY = "docker-compose.stt.yml"
STT_VOLUME = "lumogis_stt_models"
STT_IMAGE_PREFIX = "ghcr.io/speaches-ai/speaches"

# Web search (LUM-56): SearXNG, off until Admin turns it on (``websearch`` profile).
WEBSEARCH_PROFILE = "websearch"
WEBSEARCH_SERVICE = "searxng"
WEBSEARCH_OVERLAY = "docker-compose.searxng.yml"
WEBSEARCH_IMAGE_PREFIX = "docker.io/searxng/searxng:"
# Text cleaner (LUM-1124): off until Admin turns it on (``cleaner`` profile).
CLEANER_PROFILE = "cleaner"
CLEANER_SERVICE = "lumogis-cleaner"
CLEANER_NETWORK = "cleaner"
CLEANER_OVERLAY = "docker-compose.cleaner.yml"

# The Release pulls FalkorDB's engine-only image (no browser, no extras); a
# checkout keeps the full image. A literal pin: in the base file FALKORDB_IMAGE is
# the backup's build argument and defaults to the full image.
RELEASE_FALKORDB_IMAGE = "falkordb/falkordb-server:v4.18.1"
TAG = "${LUMOGIS_VERSION:-release}"

# The install folder as the Docker engine sees it. ``${PWD}`` on Linux and macOS;
# on Windows ``.env`` sets LUMOGIS_HOST_DIR (scripts/install/install.ps1).
HOST_DIR = "${LUMOGIS_HOST_DIR:-${PWD}}"
# Published beside the compose file, byte for byte.
SETUP_SCRIPT = ROOT / "scripts" / "install" / "install.ps1"

# The graphics card file ships beside the release compose file. It only adds
# settings to services that file already has.
GPU_OVERLAY = "docker-compose.gpu.yml"
GPU_HEADER = (
    "# Lumogis: NVIDIA graphics card file. Keep it next to docker-compose.yml (.env: COMPOSE_FILE).\n"
    "# Do not edit it; see docs/guides/gpu-setup.md on GitHub.\n"
)

# Development mounts whose contents ship inside the images.
BAKED_MOUNTS = frozenset(
    {"./postgres/init.sql", "./docker/caddy/Caddyfile", "./docker/caddy/preflight.sh"}
)
# Bind sources allowed in the release file: the install folder, the host data
# directories (their defaults are relative to the install folder) and the socket.
DATA_DIR_VARS = frozenset({"WORKSPACE_HOST_DIR", "FILESYSTEM_ROOT", "BACKUP_HOST_DIR"})
ALLOWED_ABSOLUTE = frozenset({"/var/run/docker.sock"})

HEADER_RELEASE = "# lumogis-release: "
HEADER_FINGERPRINT = "# lumogis-compose: "


class Violation(Exception):
    pass


def _reject_yaml_features(text: str) -> None:
    """Anchors, aliases and tags would not survive a load / dump round trip."""
    for token in yaml.scan(text):
        kind = type(token).__name__
        if kind in ("AnchorToken", "AliasToken", "TagToken"):
            raise Violation(
                f"the base compose file uses YAML {kind}; the generator does not support it"
            )


def _split_volume(spec: str) -> list[str]:
    """Split a short-syntax volume on ':' outside ``${...}`` (defaults contain ':-')."""
    parts, buf, depth, i = [], [], 0, 0
    while i < len(spec):
        if spec.startswith("${", i):
            depth += 1
            buf.append("${")
            i += 2
            continue
        ch = spec[i]
        if ch == "}" and depth:
            depth -= 1
        if ch == ":" and depth == 0:
            parts.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
        i += 1
    parts.append("".join(buf))
    return parts


def _source_and_target(volume) -> tuple[str, str, str]:
    """Return (source, target, rest) for short or long volume syntax."""
    if isinstance(volume, dict):
        return str(volume.get("source", "")), str(volume.get("target", "")), ""
    parts = _split_volume(str(volume))
    if len(parts) == 1:
        return "", parts[0], ""
    return parts[0], parts[1], ":".join(parts[2:])


_VAR = re.compile(r"^\$\{([A-Z0-9_]+)(:?-([^}]*))?\}(.*)$")


def classify_source(source: str) -> str:
    """Return one of: named, install-folder, data-dir, socket, baked, or raise Violation."""
    if not source:
        return "anonymous"
    if source in (".", HOST_DIR):  # HOST_DIR: exactly this text, no wider pattern
        return "install-folder"
    if source in BAKED_MOUNTS:
        return "baked"
    m = _VAR.match(source)
    if m:
        name, default, rest = m.group(1), m.group(3) or "", m.group(4)
        if name in DATA_DIR_VARS and not rest:
            return "data-dir"
        if name == "PWD" and not rest:
            return "install-folder"
        raise Violation(
            f"bind source {source!r} uses ${{{name}}}"
            + (f" with default {default!r}" if default else "")
            + "; only the data-directory variables may appear in a release install"
        )
    if source.startswith(("./", "../")):
        raise Violation(f"bind source {source!r} points into the source checkout")
    if source.startswith("/"):
        if source in ALLOWED_ABSOLUTE:
            return "socket"
        raise Violation(f"bind source {source!r} is an absolute host path")
    if "/" in source or source.startswith("~"):
        raise Violation(f"bind source {source!r} is a host path")
    return "named"


# Top-level keys whose files would have to come from the checkout.
CHECKOUT_TOP_LEVEL = ("configs", "secrets", "include")


def _reject_checkout_features(base: dict) -> None:
    for key in CHECKOUT_TOP_LEVEL:
        if base.get(key):
            raise Violation(f"top-level {key!r} reads files from the checkout")
    for name, svc in (base.get("services") or {}).items():
        if "extends" in svc:
            raise Violation(f"service {name!r} uses extends:, which reads another file")
        env_file = svc.get("env_file")
        files = env_file if isinstance(env_file, list) else [env_file] if env_file else []
        for f in files:
            path = f.get("path") if isinstance(f, dict) else f
            if path != ".env":
                raise Violation(
                    f"service {name!r} env_file {path!r}: only .env sits next to the release file"
                )


def load_graph_overlays(compose_dir: Path) -> dict:
    """Read the two graph overlays that sit next to the base compose file."""
    docs = []
    for name in GRAPH_OVERLAYS:
        path = compose_dir / name
        try:
            text = path.read_text(encoding="utf-8")
        except OSError as exc:
            raise Violation(f"cannot read {path}: {exc}") from exc
        _reject_yaml_features(text)
        docs.append(yaml.safe_load(text) or {})
    return {"falkordb": docs[0], "graph": docs[1]}


def load_stt_overlay(compose_dir: Path) -> dict:
    """Read the speech-to-text overlay that sits next to the base compose file."""
    return load_overlay(compose_dir, STT_OVERLAY)


def _stt_service(stt_overlay: dict) -> dict:
    """The ``lumogis-stt`` service for the Release: the overlay's, under its profile."""
    src = (stt_overlay.get("services") or {}).get(STT_SERVICE)
    if not src:
        raise Violation(f"{STT_OVERLAY} no longer defines {STT_SERVICE}")
    svc = dict(src)
    svc.pop("ports", None)  # no host port in a household install
    env = dict(svc.get("environment") or {})
    env.pop("DEFAULT_MODEL", None)  # Speaches 0.8 ignores it; Core installs the model
    if env:
        svc["environment"] = env
    else:
        svc.pop("environment", None)
    svc["profiles"] = [STT_PROFILE]
    return svc


def load_overlay(compose_dir: Path, name: str) -> dict:
    """Read an optional part's overlay that sits next to the base compose file."""
    path = compose_dir / name
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise Violation(f"cannot read {path}: {exc}") from exc
    _reject_yaml_features(text)
    return yaml.safe_load(text) or {}


def load_websearch_overlay(compose_dir: Path) -> dict:
    return load_overlay(compose_dir, WEBSEARCH_OVERLAY)


def load_cleaner_overlay(compose_dir: Path) -> dict:
    return load_overlay(compose_dir, CLEANER_OVERLAY)


def _websearch_service(overlay: dict) -> dict:
    """The ``searxng`` service for the Release: the overlay's, under its profile."""
    src = (overlay.get("services") or {}).get(WEBSEARCH_SERVICE)
    if not src:
        raise Violation(f"{WEBSEARCH_OVERLAY} no longer defines {WEBSEARCH_SERVICE}")
    svc = dict(src)
    svc.pop("ports", None)  # no host port in a household install
    svc["profiles"] = [WEBSEARCH_PROFILE]
    return svc


def _cleaner_service(overlay: dict) -> dict:
    """The ``lumogis-cleaner`` service for the Release: the published image, under its profile."""
    src = (overlay.get("services") or {}).get(CLEANER_SERVICE)
    if not src:
        raise Violation(f"{CLEANER_OVERLAY} no longer defines {CLEANER_SERVICE}")
    svc = {k: v for k, v in src.items() if k not in ("build", "pull_policy", "image")}
    image = f"ghcr.io/lumogis/{IMAGES[CLEANER_SERVICE]}:{TAG}"
    return {"image": image, **svc, "profiles": [CLEANER_PROFILE]}


def _graph_services(overlays: dict, base: dict) -> tuple[dict, dict, dict]:
    """Return (falkordb, lumogis-graph, backup volume additions) for the Release."""
    fk_src = (overlays["falkordb"].get("services") or {}).get("falkordb")
    lg_src = (overlays["graph"].get("services") or {}).get("lumogis-graph")
    if not fk_src or not lg_src:
        raise Violation("the graph overlays no longer define falkordb and lumogis-graph")
    falkordb = dict(fk_src)
    falkordb["image"] = RELEASE_FALKORDB_IMAGE
    falkordb.pop("ports", None)  # no host port in a household install
    falkordb["profiles"] = [GRAPH_PROFILE]

    graph = dict(lg_src)
    graph.pop("build", None)
    graph.pop("pull_policy", None)
    graph["image"] = f"ghcr.io/lumogis/{IMAGES['lumogis-graph']}:{TAG}"
    graph = {"image": graph.pop("image"), **graph}
    graph["profiles"] = [GRAPH_PROFILE]

    backup_volume = "falkordb_data:/var/lib/falkordb/data"
    return falkordb, graph, {"backup_volume": backup_volume}


def transform(
    base: dict,
    overlays: dict | None = None,
    stt_overlay: dict | None = None,
    websearch_overlay: dict | None = None,
    cleaner_overlay: dict | None = None,
) -> dict:
    _reject_checkout_features(base)
    services = base.get("services") or {}
    dropped = {name for name, svc in services.items() if svc.get("profiles")}
    out_services: dict = {}
    graph_extra: dict = {}
    if overlays is not None:
        falkordb, graph, graph_extra = _graph_services(overlays, base)
    stt_svc = _stt_service(stt_overlay) if stt_overlay is not None else None
    web_svc = _websearch_service(websearch_overlay) if websearch_overlay is not None else None
    for name, svc in services.items():
        if name in dropped:
            continue
        svc = dict(svc)
        if "build" in svc:
            if name not in IMAGES:
                raise Violation(f"service {name!r} is built but has no published image name")
            svc.pop("build")
            svc.pop("pull_policy", None)
            svc["image"] = f"ghcr.io/lumogis/{IMAGES[name]}:{TAG}"
            # keep image first for readability
            svc = {"image": svc.pop("image"), **svc}
        deps = svc.get("depends_on")
        if isinstance(deps, dict):
            svc["depends_on"] = {k: v for k, v in deps.items() if k not in dropped}
        elif isinstance(deps, list):
            svc["depends_on"] = [d for d in deps if d not in dropped]
        if "volumes" in svc:
            kept = []
            for vol in svc["volumes"]:
                source, _target, _rest = _source_and_target(vol)
                if classify_source(source) == "baked":
                    continue
                kept.append(vol)
            svc["volumes"] = kept
        if name == "backup" and graph_extra:
            # The overlay mounts the FalkorDB data volume into backup so it can
            # copy the dump. Not its depends_on: an unprofiled service cannot wait
            # for a profiled one.
            svc["volumes"] = list(svc.get("volumes") or []) + [graph_extra["backup_volume"]]
        if name == "stack-control":
            env = dict(svc.get("environment") or {})
            env["HOST_PROJECT_DIR"] = HOST_DIR
            env["COMPOSE_PROJECT_NAME"] = "${COMPOSE_PROJECT_NAME:-lumogis}"
            svc["environment"] = env
            # Long form: a ':' in the nested default is never read as a separator,
            # and a wrong path is an error instead of a new empty folder.
            svc["volumes"] = list(svc.get("volumes") or []) + [
                {
                    "type": "bind",
                    "source": HOST_DIR,
                    "target": HOST_DIR,
                    "read_only": True,
                    "bind": {"create_host_path": False},
                }
            ]
        out_services[name] = svc
    if overlays is not None:
        out_services["falkordb"] = falkordb
        out_services["lumogis-graph"] = graph
    if stt_svc is not None:
        out_services[STT_SERVICE] = stt_svc
    if web_svc is not None:
        out_services[WEBSEARCH_SERVICE] = web_svc
    if cleaner_overlay is not None:
        out_services[CLEANER_SERVICE] = _cleaner_service(cleaner_overlay)
    out = dict(base)
    out["services"] = out_services
    if overlays is not None:
        volumes = dict(base.get("volumes") or {})
        for overlay in (overlays["falkordb"], overlays["graph"]):
            for vol, spec in (overlay.get("volumes") or {}).items():
                volumes.setdefault(vol, spec)
        out["volumes"] = volumes
    if stt_overlay is not None:
        volumes = dict(out.get("volumes") or base.get("volumes") or {})
        for vol, spec in (stt_overlay.get("volumes") or {}).items():
            volumes.setdefault(vol, spec)
        out["volumes"] = volumes
    return out


def render_body(doc: dict) -> str:
    return yaml.safe_dump(doc, sort_keys=False, default_flow_style=False, width=1000)


def fingerprint(body: str) -> str:
    return hashlib.sha256(body.encode("utf-8")).hexdigest()[:16]


def render(doc: dict, version: str) -> str:
    body = render_body(doc)
    header = "\n".join(
        [
            "# Lumogis — docker-compose.yml for installing from published images.",
            "#",
            "# Install (in an empty folder, with example.env saved as .env):",
            "#   docker compose up -d",
            "# Update:",
            "#   docker compose pull && docker compose up -d",
            "#",
            "# Generated from the repository's docker-compose.yml by",
            "# scripts/release/build_release_compose.py. Do not edit it: put local changes",
            "# in docker-compose.override.yml, which Compose merges automatically.",
            "# Run Compose from this folder (stack-control is given it as ${PWD}, or as",
            "# LUMOGIS_HOST_DIR when .env sets it, as the Windows setup does).",
            "# Upgrading and backups: docs/deployment/upgrading.md on GitHub.",
            f"{HEADER_RELEASE}{version}",
            f"{HEADER_FINGERPRINT}{fingerprint(body)}",
            "",
        ]
    )
    return header + "\n" + body


def check(doc: dict) -> list[str]:
    """Post-generation contract; returns a list of problems."""
    problems: list[str] = []
    for name, svc in doc["services"].items():
        if "build" in svc or "pull_policy" in svc:
            problems.append(f"service {name!r} still has build: or pull_policy:")
        if name in IMAGES and svc.get("image") != f"ghcr.io/lumogis/{IMAGES[name]}:{TAG}":
            problems.append(f"service {name!r} image is {svc.get('image')!r}")
        for vol in svc.get("volumes") or []:
            source, _t, _r = _source_and_target(vol)
            try:
                if classify_source(source) == "baked":
                    problems.append(f"service {name!r} still mounts {source!r}")
            except Violation as exc:
                problems.append(str(exc))
        profiles = svc.get("profiles")
        if profiles and not (set(profiles) <= RELEASE_PROFILES):
            problems.append(
                f"service {name!r} is profile-only ({sorted(profiles)}); "
                f"a release file only carries {sorted(RELEASE_PROFILES)}"
            )
        if name in GRAPH_SERVICES and profiles != [GRAPH_PROFILE]:
            problems.append(f"service {name!r} must sit under profiles: [{GRAPH_PROFILE}]")
        if name == STT_SERVICE and profiles != [STT_PROFILE]:
            problems.append(f"service {name!r} must sit under profiles: [{STT_PROFILE}]")
        if name == WEBSEARCH_SERVICE and profiles != [WEBSEARCH_PROFILE]:
            problems.append(f"service {name!r} must sit under profiles: [{WEBSEARCH_PROFILE}]")
        if name == CLEANER_SERVICE and profiles != [CLEANER_PROFILE]:
            problems.append(f"service {name!r} must sit under profiles: [{CLEANER_PROFILE}]")
        optional = GRAPH_SERVICES + (STT_SERVICE, WEBSEARCH_SERVICE, CLEANER_SERVICE)
        if name not in optional and profiles:
            problems.append(f"service {name!r} must not be in a profile in a release file")
    missing = set(IMAGES) - set(doc["services"])
    if missing:
        problems.append(f"missing Lumogis services: {sorted(missing)}")
    missing_graph = set(GRAPH_SERVICES) - set(doc["services"])
    if missing_graph:
        problems.append(f"missing graph services: {sorted(missing_graph)}")
    falkordb = doc["services"].get("falkordb") or {}
    if falkordb:
        if falkordb.get("image") != RELEASE_FALKORDB_IMAGE:
            problems.append(f"falkordb image is {falkordb.get('image')!r}")
        if falkordb.get("ports"):
            problems.append("falkordb publishes a host port in a release file")
    problems.extend(_qdrant_problems(doc))
    problems.extend(_stt_problems(doc))
    problems.extend(_websearch_problems(doc))
    problems.extend(_cleaner_problems(doc))
    problems.extend(_structural_problems(doc))
    return problems


def _websearch_problems(doc: dict) -> list[str]:
    """What the Release must hold for SearXNG: no exposure, pinned, hardened (LUM-56)."""
    svc = doc["services"].get(WEBSEARCH_SERVICE)
    if not svc:
        return [f"missing web search service: {WEBSEARCH_SERVICE!r}"]
    name = WEBSEARCH_SERVICE
    problems: list[str] = []
    if svc.get("ports"):
        problems.append(f"{name} publishes a host port in a release file")
    if svc.get("env_file"):
        problems.append(f"{name} must not read an env_file")
    image = str(svc.get("image") or "")
    if not image.startswith(WEBSEARCH_IMAGE_PREFIX):
        problems.append(f"{name} image is {image!r}, not {WEBSEARCH_IMAGE_PREFIX}")
    elif "@sha256:" not in image:
        problems.append(f"{name} image is not pinned by digest: {image!r}")
    names = _networks(svc)
    if names != ["websearch"]:
        problems.append(f"{name} must be on the websearch network only, not {names!r}")
    if not svc.get("mem_limit"):
        problems.append(f"{name} has no mem_limit")
    if svc.get("cap_drop") != ["ALL"]:
        problems.append(f"{name} must set cap_drop: [ALL]")
    if "no-new-privileges:true" not in (svc.get("security_opt") or []):
        problems.append(f"{name} must set no-new-privileges:true")
    if svc.get("read_only") is not True:
        problems.append(f"{name} must have a read-only root filesystem")
    env = svc.get("environment") or {}
    if not env.get("LUMOGIS_SEARXNG_SETTINGS_SHA"):
        problems.append(f"{name} must carry LUMOGIS_SEARXNG_SETTINGS_SHA")
    mounts = [v for v in (svc.get("volumes") or []) if isinstance(v, dict)]
    config_mounts = [v for v in mounts if v.get("source") == "searxng-config"]
    if not config_mounts or not all(v.get("read_only") is True for v in config_mounts):
        problems.append(f"{name} must mount searxng-config read-only")
    return problems


def _networks(svc: dict) -> list[str]:
    nets = svc.get("networks")
    return list(nets) if isinstance(nets, (list, dict)) else []


# All that the text cleaner may set. Anything else could open a way in or out.
CLEANER_KEYS = frozenset(
    "image profiles networks dns user mem_limit pids_limit cap_drop security_opt read_only tmpfs"
    " logging restart healthcheck".split()
)


def _cleaner_problems(doc: dict) -> list[str]:
    """What the Release must hold for the text cleaner: it reads private text, so it has no
    way out, no secret, no storage, and shares its network with Core alone (LUM-1124)."""
    name = CLEANER_SERVICE
    svc = doc["services"].get(name)
    if not svc:
        return [f"missing text cleaner service: {name!r}"]
    problems: list[str] = []
    for key in sorted(set(svc) - CLEANER_KEYS):
        problems.append(f"{name} must not set {key}")
    if _networks(svc) != [CLEANER_NETWORK]:
        problems.append(f"{name} must be on the {CLEANER_NETWORK} network only")
    network = (doc.get("networks") or {}).get(CLEANER_NETWORK) or {}
    if network != {"internal": True, "enable_ipv6": False}:
        problems.append(
            f"network {CLEANER_NETWORK!r} must be internal: true, enable_ipv6: false, no more"
        )
    members = {
        n
        for n, s in doc["services"].items()
        if CLEANER_NETWORK in _networks(s) or s.get("network_mode") == f"service:{name}"
    }
    if members != {name, "orchestrator"}:
        problems.append(f"network {CLEANER_NETWORK!r} has the wrong members: {sorted(members)}")
    core = _networks(doc["services"].get("orchestrator") or {})
    if "default" not in core:
        problems.append("orchestrator must stay on the default network")
    if svc.get("dns") != ["127.0.0.1"]:
        problems.append(f"{name} must set dns: [127.0.0.1]")
    if not svc.get("mem_limit"):
        problems.append(f"{name} has no mem_limit")
    if not svc.get("pids_limit"):
        problems.append(f"{name} has no pids_limit")
    if svc.get("user") != "1001:1001":
        problems.append(f"{name} must run as user 1001:1001")
    if svc.get("cap_drop") != ["ALL"] or svc.get("cap_add") or svc.get("privileged"):
        problems.append(f"{name} must drop every capability")
    if "no-new-privileges:true" not in (svc.get("security_opt") or []):
        problems.append(f"{name} must set no-new-privileges:true")
    if svc.get("read_only") is not True:
        problems.append(f"{name} must have a read-only root filesystem")
    return problems


def _stt_problems(doc: dict) -> list[str]:
    """The speech-to-text rules (LUM-995). The image equals the overlay's by construction
    (transform copies it, ``test_stt_image_is_the_overlay_digest`` pins it): check() sees
    only the generated document, so it checks the shape, not the equality."""
    problems: list[str] = []
    stt = doc["services"].get(STT_SERVICE)
    if not stt:
        return [f"missing speech-to-text service: {STT_SERVICE!r}"]
    if stt.get("ports"):
        problems.append(f"{STT_SERVICE} publishes a host port in a release file")
    image = str(stt.get("image") or "")
    if not image.startswith(STT_IMAGE_PREFIX):
        problems.append(f"{STT_SERVICE} image is {image!r}, not {STT_IMAGE_PREFIX}")
    if "@sha256:" not in image:
        problems.append(f"{STT_SERVICE} image is not pinned by digest: {image!r}")
    env = stt.get("environment") or {}
    if str(env.get("HF_HUB_DISABLE_TELEMETRY")) != "1":
        problems.append(f"{STT_SERVICE} must set HF_HUB_DISABLE_TELEMETRY to 1 (telemetry off)")
    for vol in (doc["services"].get("backup") or {}).get("volumes") or []:
        source, _t, _r = _source_and_target(vol)
        if source == STT_VOLUME:
            problems.append(f"the speech model volume {STT_VOLUME!r} must not be backed up")
    return problems


def _qdrant_problems(doc: dict) -> list[str]:
    """Qdrant posts usage data to its maker every hour unless it is told not to."""
    env = (doc["services"].get("qdrant") or {}).get("environment") or {}
    if str(env.get("QDRANT__TELEMETRY_DISABLED")) != "true":
        return ['qdrant must set QDRANT__TELEMETRY_DISABLED to "true" (telemetry off)']
    return []


def _depends_on_targets(svc: dict) -> list[str]:
    deps = svc.get("depends_on")
    if isinstance(deps, dict):
        return list(deps)
    if isinstance(deps, list):
        return [str(d) for d in deps]
    return []


def _structural_problems(doc: dict) -> list[str]:
    """No-Docker checks Compose would otherwise make: dangling names fail only at ``up``."""
    problems: list[str] = []
    services = doc["services"]
    declared = set((doc.get("volumes") or {}).keys())
    for name, svc in services.items():
        for target in _depends_on_targets(svc):
            if target not in services:
                problems.append(f"service {name!r} depends_on {target!r}, which is not in the file")
                continue
            # An unprofiled service cannot wait for a profiled one: it would stop
            # `docker compose up` before the profile is on.
            if not svc.get("profiles") and services[target].get("profiles"):
                problems.append(
                    f"service {name!r} (no profile) depends_on {target!r}, which is profile-only"
                )
        for vol in svc.get("volumes") or []:
            source, _t, _r = _source_and_target(vol)
            try:
                kind = classify_source(source)
            except Violation:
                continue
            if kind == "named" and source not in declared:
                problems.append(f"service {name!r} uses volume {source!r}, which is not declared")
    return problems


# --- docker-compose.gpu.yml (graphics card) ----------------------------------


def gpu_problems(overlay: dict, doc: dict) -> list[str]:
    """The card file may not name an image, a build or a mount, nor add a service."""
    problems = [
        f"{GPU_OVERLAY} must not set top-level {key!r}" for key in sorted(set(overlay) - {"services"})
    ]
    for name, svc in (overlay.get("services") or {}).items():
        if name not in doc["services"]:
            problems.append(f"{GPU_OVERLAY} names {name!r}, which is not in the release file")
        for key in ("image", "build", "volumes", "volumes_from", "extends"):
            if key in (svc or {}):
                problems.append(f"{GPU_OVERLAY}: service {name!r} must not set {key}")
    return problems


# --- update-manifest.json (in-app update) ------------------------------------

UPDATE_MANIFEST_SOURCE = ROOT / "scripts" / "release" / "update-manifest.yml"
UPDATE_MANIFEST_SCHEMA = 1
DEFAULT_HEALTH_TIMEOUT_SEC = 600
HEALTH_TIMEOUT_RANGE = (120, 3600)
_VERSION_RE = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$")
_STEP_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,47}$")
_DOC_PREFIX = "https://github.com/lumogis/lumogis/"
_SOURCE_KEYS = frozenset({"min_in_app_from", "health_timeout_sec", "manual_steps"})
_STEP_KEYS = frozenset({"id", "introduced_in", "text", "doc"})


def load_update_manifest_source(path: Path) -> dict:
    """Read the maintainer-edited manifest source; a missing or non-mapping file is an IO/shape error."""
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise Violation(f"{path} is not a mapping")
    return data


def _version_tuple(value: str) -> tuple[int, int, int] | None:
    m = _VERSION_RE.match(value) if isinstance(value, str) else None
    return tuple(int(g) for g in m.groups()) if m else None  # type: ignore[return-value]


def _release_tuple(version: str) -> tuple[int, int, int] | None:
    """The X.Y.Z of the release being built; ``None`` for ``dev`` (ordering is not checked)."""
    m = re.match(r"^(\d+)\.(\d+)\.(\d+)(?:-[0-9A-Za-z.-]+)?$", version)
    return tuple(int(g) for g in m.groups()) if m else None  # type: ignore[return-value]


def check_update_manifest(src: dict, version: str) -> list[str]:
    """Problems with the manifest source for ``version`` (empty list = valid)."""
    problems: list[str] = []
    for key in sorted(set(src) - _SOURCE_KEYS, key=str):
        problems.append(f"update manifest: unknown key {key!r}")
    release = _release_tuple(version)

    def not_newer(label: str, value: object) -> None:
        parsed = _version_tuple(value)  # type: ignore[arg-type]
        if parsed is None:
            problems.append(f"update manifest: {label} {value!r} is not X.Y.Z")
        elif release is not None and parsed > release:
            problems.append(f"update manifest: {label} {value} is newer than the release {version}")

    not_newer("min_in_app_from", src.get("min_in_app_from"))
    timeout = src.get("health_timeout_sec", DEFAULT_HEALTH_TIMEOUT_SEC)
    lo, hi = HEALTH_TIMEOUT_RANGE
    if isinstance(timeout, bool) or not isinstance(timeout, int) or not lo <= timeout <= hi:
        problems.append(f"update manifest: health_timeout_sec {timeout!r} is not an int {lo}-{hi}")
    steps = src.get("manual_steps", [])
    if not isinstance(steps, list):
        problems.append("update manifest: manual_steps is not a list")
        return problems
    seen: set[str] = set()
    for i, step in enumerate(steps):
        where = f"manual_steps[{i}]"
        if not isinstance(step, dict):
            problems.append(f"update manifest: {where} is not a mapping")
            continue
        for key in sorted(set(step) - _STEP_KEYS, key=str):
            problems.append(f"update manifest: {where} unknown key {key!r}")
        for key in sorted(_STEP_KEYS - set(step)):
            problems.append(f"update manifest: {where} lacks {key!r}")
        sid = step.get("id")
        if not isinstance(sid, str) or not _STEP_ID_RE.match(sid):
            problems.append(f"update manifest: {where} id {sid!r} is not a short lower-case slug")
        elif sid in seen:
            problems.append(f"update manifest: duplicate manual step id {sid!r}")
        else:
            seen.add(sid)
        if "introduced_in" in step:
            not_newer(f"{where} introduced_in", step.get("introduced_in"))
        text = step.get("text")
        if not isinstance(text, str) or not 1 <= len(text) <= 400 or any(ord(c) < 32 for c in text):
            problems.append(f"update manifest: {where} text must be 1-400 plain characters")
        doc = step.get("doc")
        if not isinstance(doc, str) or not _doc_url_ok(doc):
            problems.append(f"update manifest: {where} doc is not a {_DOC_PREFIX} link")
    return problems


def _doc_url_ok(url: str) -> bool:
    parts = urlsplit(url)
    return (
        parts.scheme == "https"
        and parts.netloc == "github.com"
        and parts.path.startswith("/lumogis/lumogis/")
        and not any(ord(c) < 33 for c in url)
    )


def render_update_manifest(src: dict, version: str, compose_fingerprint: str) -> str:
    """The deterministic ``update-manifest.json`` text (sorted keys, newline end)."""
    doc = {
        "schema": UPDATE_MANIFEST_SCHEMA,
        "version": version,
        "compose_fingerprint": compose_fingerprint,
        "min_in_app_from": src["min_in_app_from"],
        "health_timeout_sec": src.get("health_timeout_sec", DEFAULT_HEALTH_TIMEOUT_SEC),
        "manual_steps": [
            {k: step[k] for k in ("id", "introduced_in", "text", "doc")}
            for step in src.get("manual_steps", [])
        ],
    }
    return json.dumps(doc, sort_keys=True, indent=2, ensure_ascii=False) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--compose", type=Path, default=ROOT / "docker-compose.yml")
    ap.add_argument("--example-env", type=Path, default=ROOT / "docker" / "release" / "example.env")
    ap.add_argument("--out", type=Path, default=ROOT / "dist" / "release")
    ap.add_argument("--update-manifest", type=Path, default=UPDATE_MANIFEST_SOURCE)
    ap.add_argument("--version", default="dev")
    ap.add_argument("--check", action="store_true", help="also verify the generated file")
    ap.add_argument(
        "--fingerprint-only", action="store_true", help="print the fingerprint, write nothing"
    )
    args = ap.parse_args(argv)

    try:
        text = args.compose.read_text(encoding="utf-8")
    except OSError as exc:
        print(f"release-compose: cannot read {args.compose}: {exc}", file=sys.stderr)
        return 2
    try:
        _reject_yaml_features(text)
        doc = transform(
            yaml.safe_load(text),
            load_graph_overlays(args.compose.parent),
            load_stt_overlay(args.compose.parent),
            load_websearch_overlay(args.compose.parent),
            load_cleaner_overlay(args.compose.parent),
        )
    except Violation as exc:
        print(f"release-compose: {exc}", file=sys.stderr)
        return 1

    if args.fingerprint_only:
        print(fingerprint(render_body(doc)))
        return 0

    gpu_path = args.compose.parent / GPU_OVERLAY
    try:
        gpu_text = gpu_path.read_text(encoding="utf-8")
    except OSError as exc:
        print(f"release-compose: cannot read {gpu_path}: {exc}", file=sys.stderr)
        return 2

    if args.check:
        try:
            _reject_yaml_features(gpu_text)
            gpu_doc = yaml.safe_load(gpu_text) or {}
        except (Violation, yaml.YAMLError) as exc:
            print(f"release-compose: {GPU_OVERLAY}: {exc}", file=sys.stderr)
            return 1
        problems = check(doc) + gpu_problems(gpu_doc, doc)
        if problems:
            for p in problems:
                print(f"release-compose: {p}", file=sys.stderr)
            return 1

    try:
        manifest_src = load_update_manifest_source(args.update_manifest)
    except OSError as exc:
        print(f"release-compose: cannot read {args.update_manifest}: {exc}", file=sys.stderr)
        return 2
    except (Violation, yaml.YAMLError) as exc:
        print(f"release-compose: {exc}", file=sys.stderr)
        return 1
    manifest_problems = check_update_manifest(manifest_src, args.version)
    if manifest_problems:
        for p in manifest_problems:
            print(f"release-compose: {p}", file=sys.stderr)
        return 1

    try:
        args.out.mkdir(parents=True, exist_ok=True)
        (args.out / "docker-compose.yml").write_text(render(doc, args.version), encoding="utf-8")
        shutil.copyfile(args.example_env, args.out / "example.env")
        (args.out / GPU_OVERLAY).write_text(GPU_HEADER + gpu_text, encoding="utf-8")
        shutil.copyfile(SETUP_SCRIPT, args.out / SETUP_SCRIPT.name)
        (args.out / "update-manifest.json").write_text(
            render_update_manifest(manifest_src, args.version, fingerprint(render_body(doc))),
            encoding="utf-8",
        )
    except OSError as exc:
        print(f"release-compose: cannot write to {args.out}: {exc}", file=sys.stderr)
        return 2
    print(
        f"release-compose: wrote {args.out / 'docker-compose.yml'}, example.env, "
        f"{GPU_OVERLAY}, {SETUP_SCRIPT.name} and update-manifest.json"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
