#!/usr/bin/env python3
"""Execute a release gate with a narrowly allowlisted governance environment."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys
from typing import Mapping

# Isolated controller Pythons (-I) ignore PYTHONPATH and do not include this
# script's directory. Pin the wrapper to its release tree before importing
# the package, matching the child PYTHONPATH set before exec.
_RELEASE_ROOT = Path(__file__).resolve().parent.parent
if str(_RELEASE_ROOT) not in sys.path:
    sys.path.insert(0, str(_RELEASE_ROOT))

from eimemory.config.runtime_recall import (
    GovernanceEnvironmentError,
    load_allowlisted_environment as _load_allowlisted_environment,
    load_runtime_recall_environment,
)


ALLOWED_KEYS = frozenset(
    {
        "EIMEMORY_LLM_COMMAND",
        "EIMEMORY_LLM_MODEL",
        "EIMEMORY_LLM_TIMEOUT_SECONDS",
        "EIMEMORY_RESEARCH_REVIEW_LLM_COMMAND",
        "EIMEMORY_RESEARCH_REVIEW_LLM_TIMEOUT_SECONDS",
        "EIMEMORY_ALLOWED_REVIEW_MODELS",
        "EIMEMORY_HERMES_BIN",
        "EIMEMORY_HERMES_AGENT_ROOT",
        "EIMEMORY_HERMES_HOME",
        "HERMES_HOME",
        "EIMEMORY_MEMORY_EVAL_DATASET",
        "EIMEMORY_OPENCLAW_BIN",
        "EIMEMORY_PROMPT_SAFETY_API_KEY",
        "EIMEMORY_PROMPT_SAFETY_BASE_URL",
        "EIMEMORY_PROMPT_SAFETY_COMMAND",
        "EIMEMORY_PROMPT_SAFETY_MAX_ATTEMPTS",
        "EIMEMORY_PROMPT_SAFETY_MODEL",
        "EIMEMORY_PROMPT_SAFETY_PROMPT",
        "EIMEMORY_PROMPT_SAFETY_PROMPT_FILES",
        "EIMEMORY_PROMPT_SAFETY_TIMEOUT_SECONDS",
    }
)
RUNTIME_AUTHORITY_KEY = "EIMEMORY_RELEASE_SCOPE_BINDINGS_FILE"



def load_governance_environment(
    path: str | Path,
    *,
    base_environment: Mapping[str, str] | None = None,
    optional: bool = False,
) -> dict[str, str]:
    return _load_allowlisted_environment(
        path, base_environment=base_environment, optional=optional, allowed_keys=ALLOWED_KEYS,
    )


def load_runtime_authority_environment(
    path: str | Path,
    *,
    base_environment: Mapping[str, str] | None = None,
    optional: bool = False,
) -> dict[str, str]:
    """Import only the operator pin path; never import RPC credentials or routes."""
    environment = dict(os.environ if base_environment is None else base_environment)
    authority = _load_allowlisted_environment(
        path, base_environment={}, optional=optional,
        allowed_keys=frozenset({RUNTIME_AUTHORITY_KEY}),
    )
    inherited = environment.get(RUNTIME_AUTHORITY_KEY, "")
    configured = authority.get(RUNTIME_AUTHORITY_KEY, "")
    if inherited and configured and inherited != configured:
        raise GovernanceEnvironmentError("runtime authority pin conflicts with inherited configuration")
    if configured:
        environment[RUNTIME_AUTHORITY_KEY] = configured
    return environment


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--env-file", required=True, type=Path)
    parser.add_argument("--optional", action="store_true")
    authority_arguments = parser.add_mutually_exclusive_group()
    authority_arguments.add_argument("--runtime-authority-env-file", type=Path)
    authority_arguments.add_argument("--optional-runtime-authority-env-file", type=Path)
    parser.add_argument("--runtime-recall-config-dir", type=Path)
    parser.add_argument("--runtime-recall-root", type=Path)
    parser.add_argument("--check-research-review", action="store_true")
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    if (args.runtime_recall_config_dir is None) != (args.runtime_recall_root is None):
        parser.error("runtime recall configuration and data roots must be supplied together")
    command = list(args.command)
    if command and command[0] == "--":
        command.pop(0)
    if not command and not args.check_research_review:
        parser.error("a command is required after --")
    if command and args.check_research_review:
        parser.error("configuration checking cannot execute a command")
    try:
        service_environment = {"PATH": os.defpath}
        if os.name == "posix":
            import pwd
            service_environment["HOME"] = pwd.getpwuid(os.geteuid()).pw_dir
        else:
            service_environment["USERPROFILE"] = str(Path.home())
        environment = load_governance_environment(
            args.env_file,
            optional=bool(args.optional),
            # systemd does not inherit the deployment controller's model route.
            base_environment=service_environment if args.check_research_review else None,
        )
        if args.runtime_recall_config_dir is not None:
            environment = load_runtime_recall_environment(args.runtime_recall_config_dir,
                args.runtime_recall_root, base_environment=environment)
        authority_path = args.runtime_authority_env_file or args.optional_runtime_authority_env_file
        if authority_path is not None:
            environment = load_runtime_authority_environment(
                authority_path, base_environment=environment,
                optional=args.optional_runtime_authority_env_file is not None,
            )
        # -I/-B protect this wrapper, not the exec'd console entry point.
        # Pin the gate to the wrapper's release instead of inherited checkout
        # paths, user-site packages, or the controller's working directory.
        environment.pop("PYTHONHOME", None)
        environment["PYTHONPATH"] = str(Path(__file__).resolve().parent.parent)
        environment["PYTHONSAFEPATH"] = "1"
        environment["PYTHONNOUSERSITE"] = "1"
        environment["PYTHONDONTWRITEBYTECODE"] = "1"
        sys.dont_write_bytecode = True
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
        if args.check_research_review:
            import json
            from eimemory.llm.research_review import research_review_configuration

            report = research_review_configuration(environment)
            print(json.dumps(report, sort_keys=True))
            return 0 if report["configuration_ok"] else 2
        from eimemory.core.python_invocation import suppress_python_bytecode

        command = suppress_python_bytecode(command)
        os.execvpe(command[0], command, environment)
    except GovernanceEnvironmentError as exc:
        parser.exit(2, f"governance environment rejected: {exc}\n")
    return 127


if __name__ == "__main__":
    raise SystemExit(main())
