from __future__ import annotations

import importlib.util
import json
import os
import socket
import struct
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load_cu():
    spec = importlib.util.spec_from_file_location("cu_sock_test", ROOT / "deploy" / "runtime_manager_current_user.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_verify_controller_waits_for_delayed_socket_bind(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cu = _load_cu()
    uid = os.geteuid()
    gid = os.getegid()
    pid = os.getpid()

    # Build a fake code path with 4 parents so code.parents[3] resolves cleanly.
    home = tmp_path / "home"
    code = home / ".local" / "lib" / "eimemory" / "control-plane"
    code.mkdir(parents=True)
    sock_dir = tmp_path / "run"
    sock_dir.mkdir(mode=0o700)
    sock_path = sock_dir / "bridge.sock"

    expected_argv = [
        "/usr/bin/python3", "-I", "-B", "-X", f"pycache_prefix={code / 'empty-pycache'}",
        str(code / "runtime_manager_bridge.py"),
    ]
    proc_cgroup = f"/user.slice/user-{uid}.slice/user@{uid}.service/app.slice/eimemory-runtime-manager.service"
    native_state = {
        "Id": "eimemory-runtime-manager.service",
        "LoadState": "loaded",
        "ActiveState": "active",
        "MainPID": str(pid),
        "ControlPID": "0",
        "ControlGroup": proc_cgroup,
        "InvocationID": "a" * 32,
        "ExecStart": "{ path=/usr/bin/python3 ; argv[]=" + " ".join(expected_argv) + " ; ignore_errors=no ; }",
        "NoNewPrivileges": "yes",
        "PrivateUsers": "no",
        "FragmentPath": str(home / ".config/systemd/user/eimemory-runtime-manager.service"),
    }

    # Stub /proc/<pid> reads so this test runs cleanly in any container namespace.
    fake_proc = tmp_path / "proc" / str(pid)
    fake_proc.mkdir(parents=True)
    (fake_proc / "status").write_text(
        f"Uid:\t{uid}\t{uid}\t{uid}\t{uid}\n"
        f"Gid:\t{gid}\t{gid}\t{gid}\t{gid}\n"
        f"NoNewPrivs:\t1\nCapEff:\t0000000000000000\nCapPrm:\t0000000000000000\nCapAmb:\t0000000000000000\n"
    )
    (fake_proc / "cgroup").write_text(f"0::{proc_cgroup}\n")
    (fake_proc / "uid_map").write_text(f"0 0 {2**32 - 1}\n")
    (fake_proc / "cmdline").write_bytes(b"\0".join(x.encode() for x in expected_argv) + b"\0")

    real_path = cu.Path
    monkeypatch.setattr(cu, "Path", lambda p: fake_proc.parent if str(p) == "/proc" else real_path(p))

    op = SimpleNamespace(
        native_state=lambda unit, props, env: {k: native_state[k] for k in props},
        canonical=lambda v: json.dumps(v, sort_keys=True, separators=(",", ":")).encode(),
        strict=lambda raw: json.loads(raw.decode()),
    )

    ready_err: list[BaseException] = []

    def delayed_server() -> None:
        try:
            time.sleep(0.15)
            srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            srv.bind(str(sock_path))
            os.chmod(sock_path, 0o660)
            srv.listen(1)
            srv.settimeout(5)
            conn, _ = srv.accept()
            with conn:
                hdr = conn.recv(4)
                size = struct.unpack(">I", hdr)[0]
                _req = conn.recv(size)
                resp = json.dumps({
                    "schema": "eimemory.runtime_manager_response.v1",
                    "ok": True,
                    "operation": "unit_state",
                    "registry_generation": 1,
                    "state": {"LoadState": "loaded"},
                }).encode()
                conn.sendall(struct.pack(">I", len(resp)) + resp)
            srv.close()
        except BaseException as exc:
            ready_err.append(exc)

    t = threading.Thread(target=delayed_server, daemon=True)
    t.start()
    proof = cu.verify_controller(op, {}, {"runtime_uid": uid, "runtime_gid": gid, "generation": 1}, sock_path, code)
    t.join(timeout=5)
    assert not ready_err, ready_err
    assert proof["peer_pid"] == pid
    assert proof["registry_generation"] == 1


def test_verify_controller_fails_fast_if_service_exits_before_socket(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cu = _load_cu()
    uid = os.geteuid()
    gid = os.getegid()
    pid = os.getpid()

    home = tmp_path / "home"
    code = home / ".local" / "lib" / "eimemory" / "control-plane"
    code.mkdir(parents=True)
    sock_dir = tmp_path / "run"
    sock_dir.mkdir(mode=0o700)
    sock_path = sock_dir / "bridge.sock"

    expected_argv = [
        "/usr/bin/python3", "-I", "-B", "-X", f"pycache_prefix={code / 'empty-pycache'}",
        str(code / "runtime_manager_bridge.py"),
    ]
    proc_cgroup = f"/user.slice/user-{uid}.slice/user@{uid}.service/app.slice/eimemory-runtime-manager.service"
    native_state = {
        "Id": "eimemory-runtime-manager.service",
        "LoadState": "loaded",
        "ActiveState": "active",
        "MainPID": str(pid),
        "ControlPID": "0",
        "ControlGroup": proc_cgroup,
        "InvocationID": "a" * 32,
        "ExecStart": "{ path=/usr/bin/python3 ; argv[]=" + " ".join(expected_argv) + " ; ignore_errors=no ; }",
        "NoNewPrivileges": "yes",
        "PrivateUsers": "no",
        "FragmentPath": str(home / ".config/systemd/user/eimemory-runtime-manager.service"),
    }
    fake_proc = tmp_path / "proc" / str(pid)
    fake_proc.mkdir(parents=True)
    (fake_proc / "status").write_text(
        f"Uid:\t{uid}\t{uid}\t{uid}\t{uid}\n"
        f"Gid:\t{gid}\t{gid}\t{gid}\t{gid}\n"
        f"NoNewPrivs:\t1\nCapEff:\t0000000000000000\nCapPrm:\t0000000000000000\nCapAmb:\t0000000000000000\n"
    )
    (fake_proc / "cgroup").write_text(f"0::{proc_cgroup}\n")
    (fake_proc / "uid_map").write_text(f"0 0 {2**32 - 1}\n")
    (fake_proc / "cmdline").write_bytes(b"\0".join(x.encode() for x in expected_argv) + b"\0")
    real_path = cu.Path
    monkeypatch.setattr(cu, "Path", lambda p: fake_proc.parent if str(p) == "/proc" else real_path(p))

    calls = {"n": 0}
    def fake_native_state(unit, props, env):
        calls["n"] += 1
        if calls["n"] >= 2:
            return {"ActiveState": "failed", "MainPID": "0", "InvocationID": "a" * 32}
        return {k: native_state[k] for k in props}

    op = SimpleNamespace(native_state=fake_native_state)
    t0 = time.monotonic()
    with pytest.raises(FileNotFoundError):
        cu.verify_controller(op, {}, {"runtime_uid": uid, "runtime_gid": gid, "generation": 1}, sock_path, code)
    assert time.monotonic() - t0 < 1.0
