#!/usr/bin/env python3
"""Re-render existing exact capture JSON for systemd; never grant new scopes."""
from __future__ import annotations

import argparse
import importlib.util
import json
from pathlib import Path
import sys

KEY = 'EIMEMORY_CAPTURE_QUERY_SCOPES'
DROPIN = 'eimemory-rpc.service.d/95-release-scope-binding.conf'
NATIVE_CAPTURE_NAME = 'zzzzzzzz-eimemory-native-capture.conf'
NATIVE_CAPTURE_SOURCE = 'eimemory-rpc.service.d/' + NATIVE_CAPTURE_NAME
NIGHTLY_NATIVE_CAPTURE = 'eimemory-nightly.service.d/' + NATIVE_CAPTURE_NAME
OBSOLETE_MIRROR = 'eimemory-nightly.service.d/95-capture-scope-mirror.conf'


def render_capture_dropin(payload: bytes) -> bytes:
    from eimemory.core.strict_json import loads
    from eimemory.evaluation.query_input_vault import parse_capture_scopes

    try:
        text = payload.decode('utf-8')
        if len(payload) > 65536 or '\0' in text or '\r' in text or not text.endswith('\n'):
            raise ValueError
        lines, found, section = [], 0, ''
        for line in text.splitlines(keepends=True):
            stripped = line.strip()
            if stripped.startswith('['):
                section = stripped
            if KEY not in line or stripped.startswith(('#', ';')):
                lines.append(line)
                continue
            if section != '[Service]' or not line.startswith('Environment='):
                raise ValueError
            rhs = line[len('Environment='):].rstrip('\n')
            if rhs.startswith('"'):
                # Only the canonical whole-assignment encoding is accepted.
                assignment = loads(rhs, max_bytes=65536)
                if not isinstance(assignment, str):
                    raise ValueError
                assignment = assignment.replace('%%', '%')
            else:
                # Repair only the observed legacy producer shape. The runtime
                # continues to require valid JSON; it never parses this syntax.
                assignment = rhs
            prefix = KEY + '='
            if not assignment.startswith(prefix):
                raise ValueError
            raw = assignment[len(prefix):]
            loads(raw, max_bytes=65536)  # Reject ambiguous duplicate JSON keys.
            parse_capture_scopes(raw)   # Same exact six-coordinate opt-in check.
            # systemd strips JSON's inner quotes unless the *whole assignment*
            # is quoted and C-escaped. Percent is a systemd specifier escape.
            lines.append('Environment=' + json.dumps((prefix + raw).replace('%', '%%'),
                ensure_ascii=False) + '\n')
            found += 1
        if found > 1:
            raise ValueError
        rendered = ''.join(lines).encode('utf-8')
        if len(rendered) > 65536:
            raise ValueError
        return rendered
    except (ValueError, TypeError, UnicodeError):
        raise ValueError('capture_scope_dropin_invalid') from None


def native_capture_dropin(payload: bytes) -> bytes:
    """Accept only an existing EnvironmentFile reference. Never copy scope values."""
    text = payload.decode('utf-8')
    if len(payload) > 4096 or '\0' in text or '\r' in text or KEY in text:
        raise ValueError
    lines = text.splitlines()
    if lines != ['[Service]', *lines[1:]] or len(lines) != 2:
        raise ValueError
    assignment = lines[1]
    prefix = 'EnvironmentFile='
    if not assignment.startswith(prefix):
        raise ValueError
    path = assignment[len(prefix):]
    if not path.startswith('/') or any(part == '..' for part in Path(path).parts):
        raise ValueError
    if not text.endswith('\n'):
        raise ValueError
    return payload



def render_binding_dropin_preferring_native_file(payload: bytes) -> bytes:
    """Drop CAPTURE_* Environment= lines when native-capture.env is the authority.

    systemd applies Environment= over EnvironmentFile= regardless of drop-in
    order. A truncated CAPTURE list in 95-release-scope-binding.conf therefore
    silently wins over /etc/eimemory/native-capture.env and drops Feishu
    natural-traffic scopes, so production recall never stores original queries
    for those agents. When the native-capture EnvironmentFile drop-in is
    present, strip CAPTURE overrides from the bindings drop-in and leave only
    release-scope bindings.
    """

    text = payload.decode('utf-8')
    if len(payload) > 65536 or '\0' in text or '\r' in text or not text.endswith('\n'):
        raise ValueError('capture_scope_dropin_invalid')
    lines: list[str] = []
    section = ''
    for line in text.splitlines(keepends=True):
        stripped = line.strip()
        if stripped.startswith('['):
            section = stripped
        if (
            section == '[Service]'
            and stripped.startswith('Environment=')
            and not stripped.startswith(('#', ';'))
            and (
                f'{KEY}=' in stripped
                or 'EIMEMORY_CAPTURE_ORIGINAL_QUERY=' in stripped
            )
        ):
            continue
        lines.append(line)
    rendered = ''.join(lines)
    for line in rendered.splitlines():
        stripped = line.strip()
        if (
            stripped.startswith('Environment=')
            and not stripped.startswith(('#', ';'))
            and (f'{KEY}=' in stripped or 'EIMEMORY_CAPTURE_ORIGINAL_QUERY=' in stripped)
        ):
            raise ValueError('capture_scope_dropin_invalid')
    if not rendered.endswith('\n'):
        raise ValueError('capture_scope_dropin_invalid')
    return rendered.encode('utf-8')


def _remove_obsolete_mirror(root: Path) -> None:
    target = root / OBSOLETE_MIRROR
    if not target.is_file() or target.is_symlink():
        return
    text = target.read_text(errors='replace')
    if not text.startswith('# eimemory-capture-scope-mirror\n'):
        return
    target.unlink()


def _sync_native_capture(root: Path, writer, *, check_only: bool) -> None:
    source = root / NATIVE_CAPTURE_SOURCE
    if not source.is_file():
        return
    expected = native_capture_dropin(source.read_bytes())
    target = root / NIGHTLY_NATIVE_CAPTURE
    if not target.exists():
        if not check_only:
            _create_mirror(target, expected)
        return

    def render_existing(current: bytes) -> bytes:
        native_capture_dropin(current)
        return expected

    writer.write_payload_refresh(target, render_existing, check_only=check_only)


def _create_mirror(target: Path, payload: bytes) -> None:
    import os
    target = Path(os.path.abspath(target))
    directory = os.open('/', os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        parts = target.parent.parts[1:]
        for index, component in enumerate(parts):
            try:
                child = os.open(component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                                dir_fd=directory)
            except FileNotFoundError:
                if index != len(parts) - 1:
                    raise
                os.mkdir(component, 0o755, dir_fd=directory)
                child = os.open(component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                                dir_fd=directory)
            os.close(directory)
            directory = child
        parent = os.fstat(directory)
        if parent.st_uid not in {os.geteuid(), 0} or parent.st_mode & 0o022:
            raise RuntimeError('capture_scope_dropin_invalid')
        fd = os.open(target.name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                     0o600, dir_fd=directory)
        try:
            os.write(fd, payload)
            os.fsync(fd)
        finally:
            os.close(fd)
        os.fsync(directory)
    finally:
        os.close(directory)


def repair_capture_dropin(root: Path, *, check_only: bool = False) -> dict:
    # Load the fixed reviewed sibling even under python -I. No PATH import or
    # live release/config is used as executable input.
    helper = Path(__file__).with_name('refresh_user_control_plane_commit.py')
    spec = importlib.util.spec_from_file_location('_capture_dropin_writer', helper)
    writer = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(writer)
    target = root / DROPIN
    native_present = (root / NATIVE_CAPTURE_SOURCE).is_file()
    # Prefer EnvironmentFile=/etc/eimemory/native-capture.env whenever that
    # drop-in exists. Rendering CAPTURE into 95 would override it at runtime.
    render = (render_binding_dropin_preferring_native_file
              if native_present else render_capture_dropin)
    configured = writer.write_payload_refresh(target, render,
        check_only=check_only, missing_ok=True)
    if not check_only:
        _remove_obsolete_mirror(root)
    if not configured and not native_present:
        # Do not create an allowlist or enable capture on an unconfigured host.
        return {'capture_scope_dropin': 'not_configured'}
    _sync_native_capture(root, writer, check_only=check_only)
    if not configured:
        return {'capture_scope_dropin': 'not_configured'}
    return {'capture_scope_dropin': 'validated' if check_only else 'rendered'}


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument('--systemd-root', type=Path, required=True)
    parser.add_argument('--check-only', action='store_true')
    args = parser.parse_args(argv)
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    try:
        result = repair_capture_dropin(args.systemd_root, check_only=args.check_only)
    except (ValueError, RuntimeError, OSError):
        parser.exit(2, 'capture_scope_dropin_refresh_failed\n')
    print(json.dumps(result))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
