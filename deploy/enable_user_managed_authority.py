#!/usr/bin/env python3
"""Enable managed incident authority for a current-user enrolled Runtime Manager.

Current-user enrollment publishes ``managed_incident_authority: {enabled: false}``
and installs no managed manifest or key. The root topology has an official
``enable-managed-authority`` step; the user topology had none, so the managed
knowledge checkpoint failed with ``manager_managed_authority_not_enabled``.

This is the user-mode counterpart. It runs as the runtime account and:

* requires the user control plane and a completed current-user enrollment;
* requires the live registry to be disabled (idempotent if already enabled);
* prepares a reviewed manifest for the immutable current release and the exact
  owner scopes discovered from the registry's unit scopes;
* backs up the registry (and any prior manifest/key) before writing;
* installs the manifest (0640), a fresh private key (0600) when absent, the
  receipt directory and its empty-pycache directory (0700);
* validates the candidate configuration with the installed authority module;
* publishes the registry with a CAS on the original bytes and a new generation;
* restarts the user Runtime Manager and reads the bridge back.

Default is a dry run. ``--apply`` performs the change. It never edits the
enrollment archive, never forges receipts and grants no repair permission.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import shutil
import stat
import subprocess
import sys
import time
from pathlib import Path


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _write_atomic(path: Path, raw: bytes, mode: int) -> None:
    tmp = path.with_name(f"{path.name}.tmp.{os.getpid()}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode)
    try:
        os.write(fd, raw)
        os.fsync(fd)
    finally:
        os.close(fd)
    os.chmod(tmp, mode)
    os.replace(tmp, path)


def _fail(reason: str, **extra) -> int:
    print(json.dumps({"ok": False, "enable_user_managed_authority": reason, **extra}, ensure_ascii=False))
    return 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--expected-registry-sha256", default="")
    parser.add_argument("--scope", action="append", default=[], help="optional exact owner scope JSON; default: registry unit scopes")
    args = parser.parse_args(argv)

    if os.environ.get("EIMEMORY_CONTROL_PLANE") != "user":
        return _fail("skipped_not_user_control_plane")
    if os.geteuid() <= 0:
        return _fail("must_run_as_runtime_account")
    os.environ.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    os.environ.setdefault("DBUS_SESSION_BUS_ADDRESS", f"unix:path=/run/user/{os.getuid()}/bus")

    home = Path.home()
    authority = home / ".config/eimemory/control-plane"
    state = home / ".local/state/eimemory/control-plane"
    code = home / ".local/lib/eimemory/control-plane"
    reg_path = authority / "runtime-manager.v1.json"
    man_path = authority / "managed-code-incident-manifest.v1.json"
    key_path = authority / "managed-incident-proof.key"
    receipts = state / "managed-incident-receipts"
    if not reg_path.is_file():
        return _fail("registry_missing")

    contract = _load("eimemory_runtime_manager_contract", code / "runtime_manager_contract.py")
    helper_path = code / "user_control_plane.py"
    if helper_path.is_file():
        helper = _load("enable_reviewed_user_control", helper_path)
        if hasattr(helper, "require_completed_current_enrollment"):
            helper.require_completed_current_enrollment()

    old = reg_path.read_bytes()
    old_sha = hashlib.sha256(old).hexdigest()
    if args.expected_registry_sha256 and args.expected_registry_sha256 != old_sha:
        return _fail("registry_cas_mismatch", registry_sha256=old_sha)
    reg = contract.validate_registry(contract.strict_json(old))
    current_mia = reg.get("managed_incident_authority")
    if isinstance(current_mia, dict) and current_mia.get("enabled") is True:
        print(json.dumps({"ok": True, "enable_user_managed_authority": "already_enabled",
                          "manifest_sha256": current_mia.get("manifest_sha256")}))
        return 0
    if current_mia != {"enabled": False}:
        return _fail("registry_managed_authority_unexpected", value=current_mia)

    current = Path("/opt/eimemory/current").resolve(strict=True)
    commit = current.name
    controller = str(reg.get("controller_commit") or reg["runtime_commit"])
    if reg["runtime_commit"] != commit:
        return _fail("registry_runtime_commit_mismatch", registry=reg["runtime_commit"], current=commit)
    if controller != commit:
        return _fail("registry_controller_commit_mismatch", controller=controller, current=commit)

    if args.scope:
        scopes = [json.loads(item) for item in args.scope]
    else:
        unique = {}
        for scope in (reg.get("unit_scopes") or {}).values():
            unique[json.dumps(scope, sort_keys=True)] = scope
        scopes = list(unique.values())
    if not scopes:
        return _fail("owner_scopes_undiscovered")

    sys.path.insert(0, str(current))
    from eimemory.ops.prepare_managed_incident_authority import prepare_manifest

    previous = hashlib.sha256(man_path.read_bytes()).hexdigest() if man_path.is_file() else ""
    manifest = prepare_manifest(
        database_path="/var/lib/eimemory/state/eimemory.sqlite",
        source_directory=str(current),
        scopes=scopes,
        release_commit=controller,
        previous_manifest_digest=previous,
    )
    man_raw = json.dumps(manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()
    man_sha = hashlib.sha256(man_raw).hexdigest()

    fresh = dict(reg)
    fresh["managed_incident_authority"] = {
        "enabled": True,
        "database_path": "/var/lib/eimemory/state/eimemory.sqlite",
        "manifest_path": str(man_path),
        "manifest_sha256": man_sha,
        "receipt_directory": str(receipts),
        "key_path": str(key_path),
    }
    fresh["generation"] = contract.digest({k: v for k, v in fresh.items() if k != "generation"})
    contract.validate_registry(fresh)

    plan = {
        "ok": True,
        "enable_user_managed_authority": "planned" if not args.apply else "applying",
        "registry_sha256": old_sha,
        "commit": commit,
        "manifest_sha256": man_sha,
        "scopes": scopes,
        "producer_files": len(manifest["producer_files"]),
        "key_exists": key_path.exists(),
        "manifest_exists": man_path.exists(),
        "new_generation": fresh["generation"],
    }
    if not args.apply:
        print(json.dumps(plan, ensure_ascii=False))
        return 0

    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    backup = state / "managed-authority-enable" / f"{stamp}-{os.getpid()}"
    backup.mkdir(parents=True, mode=0o700)
    os.chmod(backup, 0o700)
    shutil.copy2(reg_path, backup / "runtime-manager.v1.json")
    for src in (man_path, key_path):
        if src.exists():
            shutil.copy2(src, backup / src.name)

    receipts.mkdir(mode=0o700, exist_ok=True)
    os.chmod(receipts, 0o700)
    empty = receipts / "empty-pycache"
    empty.mkdir(mode=0o700, exist_ok=True)
    os.chmod(empty, 0o700)
    if any(empty.iterdir()):
        return _fail("empty_pycache_not_empty", backup=str(backup))
    _write_atomic(man_path, man_raw, 0o640)
    if not key_path.exists():
        fd = os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        try:
            os.write(fd, os.urandom(32))
            os.fsync(fd)
        finally:
            os.close(fd)
        os.chmod(key_path, 0o600)
    elif stat.S_IMODE(key_path.stat().st_mode) != 0o600 or key_path.stat().st_size < 32:
        return _fail("existing_key_invalid", backup=str(backup))

    authority_module = _load("enable_reviewed_managed_authority", code / "managed_incident_proof_authority.py")
    validated = authority_module.validate_configuration(registry=fresh)

    if reg_path.read_bytes() != old or Path("/opt/eimemory/current").resolve(strict=True) != current:
        return _fail("registry_or_current_changed", backup=str(backup))
    _write_atomic(reg_path, contract.canonical(fresh), 0o640)
    (backup / "complete.json").write_text(json.dumps({
        "schema": "eimemory.user_managed_authority_enable.v1",
        "previous_registry_sha256": old_sha,
        "registry_generation": fresh["generation"],
        "manifest_sha256": man_sha,
        "release_commit": controller,
        "scopes": scopes,
    }, sort_keys=True), encoding="utf-8")

    restart = subprocess.run(["systemctl", "--user", "restart", "eimemory-runtime-manager.service"],
                             capture_output=True, text=True)
    time.sleep(2)
    active = subprocess.run(["systemctl", "--user", "is-active", "eimemory-runtime-manager.service"],
                            capture_output=True, text=True).stdout.strip()
    print(json.dumps({**plan, "enable_user_managed_authority": "enabled", "backup": str(backup),
                      "validated_manifest_digest": validated.get("manifest_digest"),
                      "manager_restart_rc": restart.returncode, "manager_active": active}, ensure_ascii=False))
    return 0 if active == "active" else 1


if __name__ == "__main__":
    raise SystemExit(main())
