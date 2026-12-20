import os
from pathlib import Path
from types import SimpleNamespace
import json
import pytest
from eimemory.adapters.hermes import outbox


def test_matching_host_root_evidence_is_accepted(monkeypatch):
    info = SimpleNamespace(st_uid=65534, st_dev=1, st_ino=2, st_mode=0o40755, st_ctime_ns=3)
    monkeypatch.setattr(outbox, '_private_user_mapping', lambda: True)
    monkeypatch.setattr(outbox.subprocess, 'run', lambda *a, **k: SimpleNamespace(returncode=0, stdout=json.dumps([0,1,2,0o40755,3])))
    assert outbox._host_root_owner(Path('/'), info)


@pytest.mark.parametrize('evidence', [[1002,1,2,0o40755,3], [0,1,9,0o40755,3], [0,1,2,0o40777,3], [0,1,2,0o40755,9]])
def test_unknown_owner_or_replaced_inode_is_rejected(monkeypatch, evidence):
    info = SimpleNamespace(st_uid=65534, st_dev=1, st_ino=2, st_mode=0o40755, st_ctime_ns=3)
    monkeypatch.setattr(outbox, '_private_user_mapping', lambda: True)
    monkeypatch.setattr(outbox.subprocess, 'run', lambda *a, **k: SimpleNamespace(returncode=0, stdout=json.dumps(evidence)))
    assert not outbox._host_root_owner(Path('/'), info)


def _root_mount_flags(monkeypatch, *, read_only):
    """Pin '/' mount flags so the fallback outcome does not depend on the host
    (inside bwrap --ro-bind / / the real root mount is read-only)."""
    real = os.statvfs

    def fake(path):
        flags = real(path).f_flag
        flags = (flags | os.ST_RDONLY) if read_only else (flags & ~os.ST_RDONLY)
        return SimpleNamespace(f_flag=flags)

    monkeypatch.setattr(outbox.os, 'statvfs', fake)


def test_host_probe_failure_stays_closed(monkeypatch):
    info = SimpleNamespace(st_uid=65534, st_dev=1, st_ino=2, st_mode=0o40755, st_ctime_ns=3)
    monkeypatch.setattr(outbox, '_private_user_mapping', lambda: True)
    monkeypatch.setattr(outbox.subprocess, 'run', lambda *a, **k: SimpleNamespace(returncode=1, stdout=''))
    _root_mount_flags(monkeypatch, read_only=False)
    assert not outbox._host_root_owner(Path('/'), info)


def test_read_only_root_admits_only_when_host_probe_failed(monkeypatch):
    info = SimpleNamespace(st_uid=65534, st_dev=1, st_ino=2, st_mode=0o40755, st_ctime_ns=3)
    monkeypatch.setattr(outbox, '_private_user_mapping', lambda: True)
    monkeypatch.setattr(outbox.subprocess, 'run', lambda *a, **k: SimpleNamespace(returncode=1, stdout=''))
    _root_mount_flags(monkeypatch, read_only=True)
    assert outbox._host_root_owner(Path('/'), info)


@pytest.mark.parametrize('evidence', [
    json.dumps([1002, 1, 2, 0o40755, 3]),
    json.dumps([0, 1, 9, 0o40755, 3]),
    'not json',
    ' ' * 513,
])
def test_read_only_root_never_overrides_contradicting_host_evidence(monkeypatch, evidence):
    info = SimpleNamespace(st_uid=65534, st_dev=1, st_ino=2, st_mode=0o40755, st_ctime_ns=3)
    monkeypatch.setattr(outbox, '_private_user_mapping', lambda: True)
    monkeypatch.setattr(outbox.subprocess, 'run', lambda *a, **k: SimpleNamespace(returncode=0, stdout=evidence))
    _root_mount_flags(monkeypatch, read_only=True)
    assert not outbox._host_root_owner(Path('/'), info)
