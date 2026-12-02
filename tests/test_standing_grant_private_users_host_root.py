from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
import json
import os

import pytest

from eimemory.governance.evolution import code_automation_policy_owner as owner
from eimemory.models.records import ScopeRef


def _patch_maps(monkeypatch, mapping: str, overflow: str = '65534\n'):
    def read_text(self, *args, **kwargs):
        path = str(self)
        if path.endswith('uid_map'):
            return mapping
        if path.endswith('overflowuid'):
            return overflow
        raise AssertionError(path)
    monkeypatch.setattr(Path, 'read_text', read_text)


def _info(uid: int, dev: int = 1, ino: int = 2, mode: int = 0o40750, ctime_ns: int = 3) -> os.stat_result:
    return SimpleNamespace(st_uid=uid, st_dev=dev, st_ino=ino, st_mode=mode, st_ctime_ns=ctime_ns)


def test_identity_namespace_still_requires_uid_zero(monkeypatch):
    _patch_maps(monkeypatch, '         0          0 4294967295\n')
    monkeypatch.setattr(owner, '_probe_host_root_owner', lambda *_a, **_k: pytest.fail('identity map must not probe'))
    assert owner._is_host_root_owned(Path('/etc'), _info(0))
    assert not owner._is_host_root_owned(Path('/etc'), _info(65534))


def test_unmapped_host_root_requires_matching_probe(monkeypatch):
    _patch_maps(monkeypatch, '      1001       1001          1\n')
    info = _info(65534, mode=0o40750)
    monkeypatch.setattr(owner.subprocess, 'run', lambda *a, **k: SimpleNamespace(
        returncode=0, stdout=json.dumps([0, 1, 2, 0o40750, 3])))
    assert owner._is_host_root_owned(Path('/etc/eimemory-code-automation-authority'), info)


@pytest.mark.parametrize('evidence', [
    [1001, 1, 2, 0o40750, 3],
    [0, 9, 2, 0o40750, 3],
    [0, 1, 8, 0o40750, 3],
    [0, 1, 2, 0o40777, 3],
    [0, 1, 2, 0o40750, 9],
])
def test_unmapped_host_root_rejects_mismatched_or_nonroot_probe(monkeypatch, evidence):
    _patch_maps(monkeypatch, '      1001       1001          1\n')
    info = _info(65534, mode=0o40750)
    monkeypatch.setattr(owner.subprocess, 'run', lambda *a, **k: SimpleNamespace(
        returncode=0, stdout=json.dumps(evidence)))
    assert not owner._is_host_root_owned(Path('/etc'), info)


def test_unmapped_host_root_rejects_in_namespace_uid_zero_without_probe(monkeypatch):
    _patch_maps(monkeypatch, '         0       1001          1\n')
    monkeypatch.setattr(owner, '_probe_host_root_owner', lambda *_a, **_k: pytest.fail(
        'in-namespace uid 0 is the service user, not host root'))
    assert not owner._is_host_root_owned(Path('/etc'), _info(0, mode=0o40755))


def test_host_probe_failure_stays_closed(monkeypatch):
    _patch_maps(monkeypatch, '      1001       1001          1\n')
    monkeypatch.setattr(owner.subprocess, 'run', lambda *a, **k: SimpleNamespace(returncode=1, stdout=''))
    assert not owner._is_host_root_owned(Path('/etc'), _info(65534))


def _grant_scope(tmp_path, monkeypatch):
    monkeypatch.setattr(owner, 'user_mode', lambda: False)
    monkeypatch.setattr(owner, 'STANDING_AUTHORITY_DIRECTORY', tmp_path)
    scope = ScopeRef('tenant', 'agent', 'workspace', 'user')
    path = owner.standing_grant_path(scope)
    path.write_text('{"schema": "fixture"}')
    path.chmod(0o640)
    tmp_path.chmod(0o750)
    return scope, path


def test_secure_read_accepts_grant_when_host_root_proof_succeeds(tmp_path, monkeypatch):
    scope, _path = _grant_scope(tmp_path, monkeypatch)
    monkeypatch.setattr(owner, '_is_host_root_owned', lambda *_a, **_k: True)
    assert owner._secure_read_standing_grant(scope) == {'schema': 'fixture'}


def test_secure_read_rejects_grant_when_host_root_proof_fails(tmp_path, monkeypatch):
    scope, _path = _grant_scope(tmp_path, monkeypatch)
    monkeypatch.setattr(owner, '_is_host_root_owned', lambda *_a, **_k: False)
    with pytest.raises(ValueError, match='standing_grant_parent_not_root_controlled'):
        owner._secure_read_standing_grant(scope)


def test_secure_read_still_rejects_group_writable_parent(tmp_path, monkeypatch):
    scope, path = _grant_scope(tmp_path, monkeypatch)
    path.parent.chmod(0o770)
    monkeypatch.setattr(owner, '_is_host_root_owned', lambda *_a, **_k: True)
    with pytest.raises(ValueError, match='standing_grant_parent_not_root_controlled'):
        owner._secure_read_standing_grant(scope)
