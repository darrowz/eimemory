#!/usr/bin/env bash
set -euo pipefail
EIMEMORY_MANAGED_CURRENT_REVALIDATION_CONTRACT=independent-post-resume.v1
export PYTHONDONTWRITEBYTECODE=1

REPO_DIR="${REPO_DIR:-$(pwd)}"
# Receipt and lineage resolve the trusted checkout from the environment.
# --repo-root alone is rejected when this is unset.
export EIMEMORY_TRUSTED_REPOSITORY_ROOT="${EIMEMORY_TRUSTED_REPOSITORY_ROOT:-$REPO_DIR}"
export EIMEMORY_DEPLOYMENT_REPO_ROOT="${EIMEMORY_DEPLOYMENT_REPO_ROOT:-$REPO_DIR}"
INSTALL_ROOT="${INSTALL_ROOT:-/opt/eimemory}"
PYTHON_BIN="${PYTHON_BIN:-/usr/bin/python3}"
SERVICE_USER="${SERVICE_USER:-$(id -un)}"
SERVICE_GROUP="${SERVICE_GROUP:-$SERVICE_USER}"
SERVICE_HOME="${SERVICE_HOME:-/home/$SERVICE_USER}"
EIMEMORY_ROOT="${EIMEMORY_ROOT:-/var/lib/eimemory}"
EIMEMORY_CONFIG_DIR="${EIMEMORY_CONFIG_DIR:-/etc/eimemory}"
EIMEMORY_LOG_DIR="${EIMEMORY_LOG_DIR:-$EIMEMORY_ROOT/logs}"
GOVERNANCE_ENV_FILE="${EIMEMORY_GOVERNANCE_ENV_FILE:-$EIMEMORY_CONFIG_DIR/governance.env}"
EVIDENCE_RECEIPT_ENV_FILE="${EIMEMORY_EVIDENCE_RECEIPT_ENV_FILE:-$EIMEMORY_CONFIG_DIR/evidence-receipt.env}"
HERMES_INTEGRATION_DEPLOY="${EIMEMORY_HERMES_INTEGRATION_DEPLOY:-1}"
HERMES_HOME_DIR="${EIMEMORY_HERMES_HOME:-$SERVICE_HOME/.hermes}"
HERMES_PYTHON="${EIMEMORY_HERMES_PYTHON:-$HERMES_HOME_DIR/hermes-agent/venv/bin/python}"
HERMES_ATTESTATION_REGISTRY="${EIMEMORY_ATTESTATION_TOKENS_FILE:-$EIMEMORY_CONFIG_DIR/attestation-producers.json}"
HERMES_ATTESTATION_TOKEN_FILE="${EIMEMORY_HERMES_ATTESTATION_TOKEN_FILE:-$EIMEMORY_CONFIG_DIR/hermes-attestation.token}"
HERMES_RECEIPT_HANDOFF_FILE="${EIMEMORY_ADAPTER_RECEIPT_HANDOFF_FILE:-$EIMEMORY_ROOT/state/adapter-receipt-handoff.sqlite3}"
USER_SYSTEMD_ENABLE_SERVICE="${USER_SYSTEMD_ENABLE_SERVICE:-1}"
USER_SYSTEMD_DIR="${USER_SYSTEMD_DIR:-$SERVICE_HOME/.config/systemd/user}"
SYSTEM_RPC_UNIT_PATH="${SYSTEM_RPC_UNIT_PATH:-/etc/systemd/system/eimemory-rpc.service}"
SYSTEM_SYSTEMD_DIR="${SYSTEM_SYSTEMD_DIR:-$(dirname "$SYSTEM_RPC_UNIT_PATH")}"
SYSTEM_RPC_DROPIN_DIR="${SYSTEM_RPC_DROPIN_DIR:-$SYSTEM_SYSTEMD_DIR/eimemory-rpc.service.d}"
OPENCLAW_LOOP_DEPLOY_VERIFY="${OPENCLAW_LOOP_DEPLOY_VERIFY:-1}"
OPENCLAW_LOOP_DEPLOY_LIVE_CHECKS="${OPENCLAW_LOOP_DEPLOY_LIVE_CHECKS:-0}"
OPENCLAW_LOOP_CONFIG_PATH="${OPENCLAW_LOOP_CONFIG_PATH:-$SERVICE_HOME/.openclaw/openclaw.json}"
OPENCLAW_LOOP_COMPAT_SCRIPT="${OPENCLAW_LOOP_COMPAT_SCRIPT:-$SERVICE_HOME/.openclaw/workspace/scripts/openclaw_loop.py}"
OPENCLAW_BIN="${OPENCLAW_BIN:-$SERVICE_HOME/n/bin/openclaw}"
EIMEMORY_OPENCLAW_ADAPTER="${EIMEMORY_OPENCLAW_ADAPTER:-auto}"
OPENCLAW_ADAPTER_ENABLED=0
EIMEMORY_POST_SWITCH_GATES="${EIMEMORY_POST_SWITCH_GATES:-1}"
EIMEMORY_RELEASE_CLOSURE_MODE="${EIMEMORY_RELEASE_CLOSURE_MODE:-auto}"
EIMEMORY_HEALTH_URL="${EIMEMORY_HEALTH_URL:-http://127.0.0.1:8091/health}"
# shellcheck source=deploy/deploy_scope_default.sh
. "$(dirname "${BASH_SOURCE[0]}")/deploy_scope_default.sh"
EIMEMORY_DEPLOY_SCOPE_TENANT="${EIMEMORY_DEPLOY_SCOPE_TENANT:-$(eimemory_default_deploy_scope_tenant)}"
EIMEMORY_DEPLOY_SCOPE_AGENT="${EIMEMORY_DEPLOY_SCOPE_AGENT:-$(eimemory_default_deploy_scope_agent)}"
EIMEMORY_DEPLOY_SCOPE_WORKSPACE="${EIMEMORY_DEPLOY_SCOPE_WORKSPACE:-$(eimemory_default_deploy_scope_workspace)}"
EIMEMORY_DEPLOY_SCOPE_USER="${EIMEMORY_DEPLOY_SCOPE_USER:-$(eimemory_default_deploy_scope_user "${SERVICE_USER}")}"
EIMEMORY_STORAGE_MIGRATION="${EIMEMORY_STORAGE_MIGRATION:-1}"
EIMEMORY_STORAGE_SNAPSHOT_ROOT="${EIMEMORY_STORAGE_SNAPSHOT_ROOT:-$EIMEMORY_ROOT/state/release-snapshots}"
EIMEMORY_STORAGE_BATCH_SIZE="${EIMEMORY_STORAGE_BATCH_SIZE:-200}"
EIMEMORY_STORAGE_MAX_BATCHES="${EIMEMORY_STORAGE_MAX_BATCHES:-10000}"
EIMEMORY_STORAGE_MAX_SECONDS="${EIMEMORY_STORAGE_MAX_SECONDS:-3600}"
EIMEMORY_STORAGE_SNAPSHOT_RETENTION="${EIMEMORY_STORAGE_SNAPSHOT_RETENTION:-2}"
EIMEMORY_DEPLOY_FAIL_STORAGE_STOP_UNIT="${EIMEMORY_DEPLOY_FAIL_STORAGE_STOP_UNIT:-}"
EIMEMORY_CODE_EVOLUTION_TRANSACTION_MODE="${EIMEMORY_CODE_EVOLUTION_TRANSACTION_MODE:-0}"
EIMEMORY_CODE_EVOLUTION_TRANSACTION_ID="${EIMEMORY_CODE_EVOLUTION_TRANSACTION_ID:-}"
EIMEMORY_CODE_EVOLUTION_AUTHORIZATION_DIGEST="${EIMEMORY_CODE_EVOLUTION_AUTHORIZATION_DIGEST:-}"
EIMEMORY_CODE_EVOLUTION_POLICY_DIGEST="${EIMEMORY_CODE_EVOLUTION_POLICY_DIGEST:-}"
EIMEMORY_CODE_EVOLUTION_PATCH_DIGEST="${EIMEMORY_CODE_EVOLUTION_PATCH_DIGEST:-}"
EIMEMORY_CODE_EVOLUTION_CANDIDATE_TREE_DIGEST="${EIMEMORY_CODE_EVOLUTION_CANDIDATE_TREE_DIGEST:-}"
EIMEMORY_CODE_EVOLUTION_VERIFICATION_RECEIPTS="${EIMEMORY_CODE_EVOLUTION_VERIFICATION_RECEIPTS:-}"
EIMEMORY_CODE_EVOLUTION_OBSERVATION_DEADLINE="${EIMEMORY_CODE_EVOLUTION_OBSERVATION_DEADLINE:-}"
EIMEMORY_CODE_EVOLUTION_PROVIDER_DIGEST="${EIMEMORY_CODE_EVOLUTION_PROVIDER_DIGEST:-}"
EIMEMORY_CODE_EVOLUTION_LINEAGE_JSON="${EIMEMORY_CODE_EVOLUTION_LINEAGE_JSON:-}"
BUSINESS_CLOSURE_OUTCOME="not_run"
CLOSURE_BLOCKED_STAGE=""
CLOSURE_BLOCKED_REASON=""
RELEASE_IMPACT_JSON=""
STORAGE_TRANSACTION_MARKER="${EIMEMORY_STORAGE_TRANSACTION_MARKER:-$EIMEMORY_ROOT/state/storage-release-transaction.json}"
STORAGE_TRANSACTION_LIBEXEC="${EIMEMORY_STORAGE_TRANSACTION_LIBEXEC:-$INSTALL_ROOT/libexec}"
STORAGE_TRANSACTION_HELPER="$STORAGE_TRANSACTION_LIBEXEC/storage-release-transaction.py"
STORAGE_DEPLOY_LOCK_PATH="${EIMEMORY_STORAGE_DEPLOY_LOCK_PATH:-$INSTALL_ROOT/.storage-release-install.lock}"
CANDIDATE_VALIDATION_LOCK_PATH="${EIMEMORY_CANDIDATE_VALIDATION_LOCK_PATH:-$INSTALL_ROOT/.candidate-validation.lock}"
STORAGE_TRANSACTION_CLEARING="$(dirname "$STORAGE_TRANSACTION_MARKER")/.$(basename "$STORAGE_TRANSACTION_MARKER").clearing"
STORAGE_TRANSACTION_RECOVERY="$(dirname "$STORAGE_TRANSACTION_MARKER")/.$(basename "$STORAGE_TRANSACTION_MARKER").recovery"

_require_nonblank_deploy_scope() {
  case "$1" in
    *[![:space:]]*) return 0 ;;
    *) return 1 ;;
  esac
}

if [ "$EIMEMORY_POST_SWITCH_GATES" = "1" ]; then
  if ! _require_nonblank_deploy_scope "$EIMEMORY_DEPLOY_SCOPE_TENANT" || \
     ! _require_nonblank_deploy_scope "$EIMEMORY_DEPLOY_SCOPE_AGENT" || \
     ! _require_nonblank_deploy_scope "$EIMEMORY_DEPLOY_SCOPE_WORKSPACE" || \
     ! _require_nonblank_deploy_scope "$EIMEMORY_DEPLOY_SCOPE_USER"; then
    echo "Deployment scope must be non-blank (tenant/agent/workspace/user)." >&2
    exit 2
  fi
fi
case "$EIMEMORY_RELEASE_CLOSURE_MODE" in
  auto|always|never) ;;
  *)
    echo "EIMEMORY_RELEASE_CLOSURE_MODE must be auto, always, or never." >&2
    exit 2
    ;;
esac
EIMEMORY_DEPLOY_FAIL_STAGE="${EIMEMORY_DEPLOY_FAIL_STAGE:-}"
COMMIT="${1:-$(git -C "$REPO_DIR" rev-parse HEAD)}"
DEPLOY_MODE="${2:-deploy}"
if [ "$#" -gt 2 ] || { [ "$DEPLOY_MODE" != "deploy" ] && [ "$DEPLOY_MODE" != "--recover-only" ]; }; then
  echo "Usage: install_immutable_release.sh <full-commit> [--recover-only]" >&2
  exit 2
fi
if [ "$DEPLOY_MODE" = "--recover-only" ] && [ "$EIMEMORY_CODE_EVOLUTION_TRANSACTION_MODE" = "1" ]; then
  echo "Recovery-only cannot create or qualify a code-evolution deployment." >&2
  exit 2
fi
RELEASE_DIR="$INSTALL_ROOT/releases/$COMMIT"
CURRENT_LINK="$INSTALL_ROOT/current"
if [[ "$PYTHON_BIN" != /* ]]; then
  echo "PYTHON_BIN must be an absolute trusted interpreter path" >&2
  exit 2
fi
if ! PYTHON_BIN="$(realpath -e -- "$PYTHON_BIN")" || [ ! -x "$PYTHON_BIN" ]; then
  echo "Unable to resolve trusted Python interpreter: $PYTHON_BIN" >&2
  exit 2
fi
if [ "$(id -u)" -eq 0 ] && ! id "$SERVICE_USER" >/dev/null 2>&1; then
  echo "service_user=failed missing user=$SERVICE_USER" >&2
  exit 2
fi
if [ -z "${EIMEMORY_CONTROL_PLANE:-}" ] && [ "$(id -u)" -ne 0 ] && \
   "$PYTHON_BIN" -I -B -c 'import os,pwd,pathlib; p=pathlib.Path(pwd.getpwuid(os.geteuid()).pw_dir)/".config/eimemory/control-plane"; raise SystemExit(0 if any(os.path.lexists(p/n) for n in ("installation.v1.json","runtime-manager.v1.json","current-user-enrollment.v1.json")) else 1)'; then
  export EIMEMORY_CONTROL_PLANE=user
fi
CONTROL_PYCACHE_PREFIX=/var/lib/eimemory-manager/empty-pycache
USER_CONTROL_STATE=""
case "${EIMEMORY_CONTROL_PLANE:-}" in
  "") ;;
  user)
    if [ "$(id -u)" -eq 0 ]; then echo "user_control_plane_nonroot_required" >&2; exit 2; fi
    USER_CONTROL_HOME="$("$PYTHON_BIN" -I -B -c 'import os,pwd; print(pwd.getpwuid(os.geteuid()).pw_dir)')"
    CONTROL_PYCACHE_PREFIX="$USER_CONTROL_HOME/.local/lib/eimemory/control-plane/empty-pycache"
    USER_CONTROL_STATE="$USER_CONTROL_HOME/.local/state/eimemory/control-plane"
    ;;
  *) echo "user_control_plane_mode_invalid" >&2; exit 2 ;;
esac
if [ -n "${EIMEMORY_STORAGE_ATTEMPT_ID:-}" ]; then
  STORAGE_ATTEMPT_ID="$EIMEMORY_STORAGE_ATTEMPT_ID"
else
  STORAGE_ATTEMPT_ID="${COMMIT}-$($PYTHON_BIN -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" -c 'import uuid; print(uuid.uuid4().hex)')"
fi
STORAGE_SNAPSHOT_DIR="$EIMEMORY_STORAGE_SNAPSHOT_ROOT/$STORAGE_ATTEMPT_ID"

_ensure_runtime_dir() {
  local path="$1"
  local mode="${2:-0750}"
  if mkdir -p "$path" 2>/dev/null; then
    chmod "$mode" "$path" 2>/dev/null || true
    if [ "$(id -u)" -eq 0 ]; then
      if id "$SERVICE_USER" >/dev/null 2>&1; then
        chown -R "$SERVICE_USER:$SERVICE_GROUP" "$path"
      else
        echo "warning: service user not found for ownership: $SERVICE_USER" >&2
      fi
    fi
  else
    echo "warning: unable to create runtime directory: $path" >&2
  fi
}

_run_as_service_user() {
  if [ "$(id -u)" -eq 0 ] && id "$SERVICE_USER" >/dev/null 2>&1; then
    if ! command -v runuser >/dev/null 2>&1; then
      echo "runuser is required for root deployment into service-user paths" >&2
      return 2
    fi
    runuser -u "$SERVICE_USER" -- "$@"
  else
    "$@"
  fi
}

_hermes_is_installed() {
  [ "$HERMES_INTEGRATION_DEPLOY" = "1" ] && \
    [ -x "$HERMES_PYTHON" ] && [ -d "$HERMES_HOME_DIR/hermes-agent" ]
}

_install_as_service_user() {
  local mode="$1"
  local source="$2"
  local target="$3"
  if [ "$(id -u)" -eq 0 ] && id "$SERVICE_USER" >/dev/null 2>&1; then
    local staged_source
    staged_source="$(mktemp)"
    if ! install -m "$mode" "$source" "$staged_source" || \
       ! chown "$SERVICE_USER:$SERVICE_GROUP" "$staged_source" || \
       ! _run_as_service_user install -m "$mode" "$staged_source" "$target"; then
      rm -f "$staged_source"
      return 2
    fi
    rm -f "$staged_source"
  else
    install -m "$mode" "$source" "$target"
  fi
}

# Prove user-manager sandbox support BEFORE changing the current link or
# stopping existing services. Do not discover an unsupported kernel on rollback.
_preflight_release_readonly() {
  if _runtime_manager_enabled; then
    _runtime_manager_control probe || return $?
    echo "release_readonly_preflight=passed manager=${EIMEMORY_CONTROL_PLANE:-system}"
    return 0
  fi
  if [ "$USER_SYSTEMD_ENABLE_SERVICE" != "1" ]; then return 0; fi
  if ! command -v systemd-run >/dev/null 2>&1; then
    echo "release_readonly_preflight=failed systemd_run_missing" >&2
    return 2
  fi
  local service_uid
  service_uid="$(id -u "$SERVICE_USER")"
  if ! _run_as_service_user env \
      XDG_RUNTIME_DIR="/run/user/$service_uid" \
      DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/$service_uid/bus" \
      systemd-run --user --quiet --wait --collect --pipe \
      --property=PrivateUsers=yes --property="ReadOnlyPaths=$INSTALL_ROOT/releases" \
      "$RELEASE_DIR/.venv/bin/python" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" -c \
      'import os,sys; sys.exit(0 if os.statvfs(sys.argv[1]).f_flag & os.ST_RDONLY else "immutable_release_mount_not_readonly")' \
      "$RELEASE_DIR"; then
    echo "release_readonly_preflight=failed current_not_switched" >&2
    return 2
  fi
  echo "release_readonly_preflight=passed"
}

# Every checkpoint calls the unchanged exact-source validator; it never cleans.
# JSON files outside the release delimit the FIRST observed failure interval.
_source_checkpoint() {
  local source_root="$1" phase="$2"
  if ! "$PYTHON_BIN" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" "$REPO_DIR/deploy/release_source_checkpoint.py" \
      --release-dir "$source_root" --releases-root "$INSTALL_ROOT/releases" \
      --repo-root "$REPO_DIR" --commit "$COMMIT" --phase "$phase" \
      --attempt-id "$STORAGE_ATTEMPT_ID" \
      --report-dir "$EIMEMORY_LOG_DIR/release-source-checkpoints"; then
    PRESERVE_FAILED_SOURCE=1
    echo "source_integrity=failed phase=$phase preserved=$source_root" >&2
    return 2
  fi
}

_clean_existing_release_and_validate_source() {
  # Reuse must not erase evidence of a prior runtime write. The separate
  # clean_release_bytecode.py CLI remains an explicit operator action only.
  "$PYTHON_BIN" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" "$REPO_DIR/deploy/clean_release_bytecode.py" \
    --validate-source --release-dir "$RELEASE_DIR" \
    --releases-root "$INSTALL_ROOT/releases" --repo-root "$REPO_DIR" --commit "$COMMIT"
}

_reject_unsupported_system_rpc_owner() {
  # Ordinary promotion owns RPC through the user manager. An active system
  # unit is the unsupported owner from docs/deployment.md. Do not build or
  # switch a release while it is still the listener.
  if _runtime_manager_job_bound || [ "$DEPLOY_MODE" = "--recover-only" ]; then
    return 0
  fi
  if [ ! -e "$SYSTEM_RPC_UNIT_PATH" ] && [ ! -L "$SYSTEM_RPC_UNIT_PATH" ]; then
    return 0
  fi
  if ! command -v systemctl >/dev/null 2>&1; then
    echo "legacy_system_rpc=state_failed systemd_unavailable" >&2
    return 2
  fi
  if systemctl is-active --quiet eimemory-rpc.service; then
    echo "legacy_system_rpc=unsupported_owner active_system_unit=$SYSTEM_RPC_UNIT_PATH" >&2
    echo "ordinary_deploy=blocked user_systemd_required" >&2
    return 2
  fi
}

_retire_system_rpc_unit() {
  if [ "${EIMEMORY_CONTROL_PLANE:-}" = user ]; then
    local legacy_owner
    legacy_owner="$(systemctl show eimemory-rpc.service --property=ActiveState --property=UnitFileState)" || return 2
    case "$legacy_owner" in
      *ActiveState=inactive*|*ActiveState=failed*) ;;
      *) echo "legacy_system_rpc=not_retired" >&2; return 2 ;;
    esac
    if ! printf '%s\n' "$legacy_owner" | grep -Eq '^UnitFileState=(disabled|masked|not-found|)$'; then
      echo "legacy_system_rpc=autostart_not_retired" >&2; return 2
    fi
    echo "legacy_system_rpc=inactive_disabled_user_deployment_verified"
    return 0
  fi
  if _runtime_manager_enabled; then
    # PID1 is the registered owner. Retiring it would destroy the new owner.
    _runtime_manager_control inventory >/dev/null || return $?
    return 0
  fi
  if ! command -v systemctl >/dev/null 2>&1; then
    if [ -e "$SYSTEM_RPC_UNIT_PATH" ] || [ -L "$SYSTEM_RPC_UNIT_PATH" ]; then
      echo "legacy_system_rpc=state_failed systemd_unavailable" >&2
      return 2
    fi
    return
  fi
  local state was_active=0 unit_present=0
  if [ -e "$SYSTEM_RPC_UNIT_PATH" ] || [ -L "$SYSTEM_RPC_UNIT_PATH" ]; then
    unit_present=1
  fi
  if systemctl is-active --quiet eimemory-rpc.service; then
    state=0
  else
    state=$?
  fi
  case "$state" in
    0) was_active=1 ;;
    3|4) ;;
    *)
      echo "legacy_system_rpc=state_failed status=$state" >&2
      return 2
      ;;
  esac
  if [ "$unit_present" = "1" ] || [ "$was_active" = "1" ]; then
    if [ "$(id -u)" -ne 0 ]; then
      echo "legacy_system_rpc=stop_failed root_required" >&2
      return 2
    fi
    if [ "$was_active" = "1" ] && ! systemctl stop eimemory-rpc.service; then
      echo "legacy_system_rpc=stop_failed" >&2
      return 2
    fi
    if systemctl is-active --quiet eimemory-rpc.service; then
      echo "legacy_system_rpc=stop_failed still_active" >&2
      return 2
    else
      state=$?
      if [ "$state" != "3" ] && [ "$state" != "4" ]; then
        echo "legacy_system_rpc=stop_failed verify_status=$state" >&2
        return 2
      fi
    fi
    if ! systemctl disable eimemory-rpc.service; then
      echo "legacy_system_rpc=disable_failed" >&2
      return 2
    fi
  fi
  if [ -e "$SYSTEM_RPC_UNIT_PATH" ] || [ -L "$SYSTEM_RPC_UNIT_PATH" ]; then
    local retired_path="$SYSTEM_RPC_UNIT_PATH.retired-by-eimemory-user-systemd"
    mv -f "$SYSTEM_RPC_UNIT_PATH" "$retired_path"
    echo "retired_systemd_unit=$retired_path"
    if ! systemctl daemon-reload; then
      echo "legacy_system_rpc=daemon_reload_failed" >&2
      return 2
    fi
  fi
}

_resolve_openclaw_adapter() {
  # Selection is topology, never a version allowlist or a failed health probe.
  # An existing but broken installation must not silently become optional.
  local present=0
  if [ -e "$OPENCLAW_BIN" ] || [ -L "$OPENCLAW_BIN" ] || \
     [ -e "$OPENCLAW_LOOP_CONFIG_PATH" ] || [ -L "$OPENCLAW_LOOP_CONFIG_PATH" ]; then
    present=1
  fi
  if [ "$USER_SYSTEMD_ENABLE_SERVICE" = "1" ] && command -v systemctl >/dev/null 2>&1; then
    local load_state
    if ! load_state="$(_user_systemctl show openclaw-gateway.service --property=LoadState --value)"; then
      echo "openclaw_adapter=failed topology_unavailable" >&2
      return 2
    fi
    case "$load_state" in
      not-found|"") ;;
      *) present=1 ;;
    esac
  fi
  case "$EIMEMORY_OPENCLAW_ADAPTER" in
    auto) OPENCLAW_ADAPTER_ENABLED="$present" ;;
    enabled) OPENCLAW_ADAPTER_ENABLED=1 ;;
    disabled) OPENCLAW_ADAPTER_ENABLED=0 ;;
    *) echo "EIMEMORY_OPENCLAW_ADAPTER must be auto, enabled, or disabled" >&2; return 2 ;;
  esac
  if [ "$OPENCLAW_ADAPTER_ENABLED" = "1" ] && \
     { [ ! -x "$OPENCLAW_BIN" ] || [ ! -e "$OPENCLAW_LOOP_CONFIG_PATH" ]; }; then
    echo "openclaw_adapter=failed selected_adapter_incomplete" >&2
    return 2
  fi
  echo "openclaw_adapter=$OPENCLAW_ADAPTER_ENABLED selection=$EIMEMORY_OPENCLAW_ADAPTER"
}

_openclaw_is_enabled() {
  [ "${OPENCLAW_ADAPTER_ENABLED:-0}" = "1" ]
}

_is_unselected_openclaw_unit() {
  if _openclaw_is_enabled; then return 1; fi
  case "$1" in
    openclaw-gateway.service|openclaw-loop-watch.service|openclaw-loop-compact.service) return 0 ;;
    *) return 1 ;;
  esac
}

_run_openclaw_loop_deploy_verify() {
  if ! _openclaw_is_enabled; then return 0; fi
  if [ "$OPENCLAW_LOOP_DEPLOY_VERIFY" != "1" ]; then
    return
  fi
  local live_arg=(--no-live)
  if [ "$OPENCLAW_LOOP_DEPLOY_LIVE_CHECKS" = "1" ]; then
    live_arg=()
  fi
  local config_arg=()
  local target_release="${1:-$RELEASE_DIR}"
  if [ -n "$OPENCLAW_LOOP_CONFIG_PATH" ] && [ -f "$OPENCLAW_LOOP_CONFIG_PATH" ]; then
    config_arg=(--config "$OPENCLAW_LOOP_CONFIG_PATH")
  fi
  "$target_release/.venv/bin/python" "$target_release/scripts/openclaw_loop.py" deploy-verify \
    --commit "$COMMIT" \
    --release-path "$target_release" \
    "${config_arg[@]}" \
    "${live_arg[@]}"
}

_install_openclaw_loop_compat_script() {
  if ! _openclaw_is_enabled; then return 0; fi
  local target_release="${1:-$RELEASE_DIR}"
  if [ -z "$OPENCLAW_LOOP_COMPAT_SCRIPT" ]; then
    return
  fi
  local compat_dir
  compat_dir="$(dirname "$OPENCLAW_LOOP_COMPAT_SCRIPT")"
  _run_as_service_user mkdir -p "$compat_dir"
  chmod +x "$target_release/scripts/openclaw_loop.py" 2>/dev/null || true
  _run_as_service_user rm -f "$OPENCLAW_LOOP_COMPAT_SCRIPT"
  _install_as_service_user 0755 \
    "$target_release/scripts/openclaw_loop.py" "$OPENCLAW_LOOP_COMPAT_SCRIPT"
}

_refresh_openclaw_plugin_registry() {
  if ! _openclaw_is_enabled; then return 0; fi
  if [ ! -x "$OPENCLAW_BIN" ]; then
    echo "openclaw_plugin_registry_refresh=failed binary_not_found" >&2
    return 2
  fi
  _run_as_service_user env HOME="$SERVICE_HOME" OPENCLAW_CONFIG_PATH="$OPENCLAW_LOOP_CONFIG_PATH" \
    timeout 240 "$OPENCLAW_BIN" plugins registry --refresh --json >/dev/null
}

_install_openclaw_bundled_bridge() {
  if ! _openclaw_is_enabled; then return 0; fi
  local target_release="${1:-$RELEASE_DIR}"
  local helper_release="${2:-$target_release}"
  if [ ! -x "$OPENCLAW_BIN" ]; then
    echo "openclaw_external_bridge=failed binary_not_found" >&2
    return 2
  fi
  # Historical helper filename; it now uses only official external loading.
  "$PYTHON_BIN" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" "$helper_release/deploy/ensure_openclaw_bundled_bridge.py" \
    --bin "$OPENCLAW_BIN" \
    --bridge-dir "$target_release/integrations/openclaw/eimemory-bridge" \
    --config "$OPENCLAW_LOOP_CONFIG_PATH" --preflight || return $?
  # External conversation hooks require explicit host authorization. Apply
  # the same trusted policy during rollback as during forward deployment.
  "$PYTHON_BIN" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" "$helper_release/deploy/ensure_openclaw_bridge_config.py" \
    --path "$OPENCLAW_LOOP_CONFIG_PATH" || return $?
  "$PYTHON_BIN" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" "$helper_release/deploy/ensure_openclaw_bundled_bridge.py" \
    --bin "$OPENCLAW_BIN" \
    --bridge-dir "$target_release/integrations/openclaw/eimemory-bridge" \
    --config "$OPENCLAW_LOOP_CONFIG_PATH"
}

_preflight_openclaw_adapter() {
  if ! _openclaw_is_enabled; then return 0; fi
  _run_as_service_user env HOME="$SERVICE_HOME" OPENCLAW_CONFIG_PATH="$OPENCLAW_LOOP_CONFIG_PATH" \
    timeout 120 "$OPENCLAW_BIN" config validate --json >/dev/null || return $?
  _refresh_openclaw_plugin_registry || return $?
  echo "openclaw_adapter_preflight=verified"
}

# A bound 64-hex transition job is the root registry controller path.
# Ordinary promotion has no such key and must use the user manager directly.
_runtime_manager_control() {
  _run_as_service_user "$PYTHON_BIN" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" "$REPO_DIR/deploy/runtime_manager_control.py" "$@"
}

_runtime_manager_job_bound() {
  [[ "${EIMEMORY_RUNTIME_TRANSITION_JOB:-}" =~ ^[0-9a-f]{64}$ ]]
}

_runtime_manager_enabled() {
  _runtime_manager_job_bound
}

_runtime_manager_phase() {
  _runtime_manager_control transition "$1"
}

_user_systemctl() {
  if _runtime_manager_job_bound; then
    _runtime_manager_control systemctl "$@"
    return
  fi
  systemctl --user "$@"
}


STORAGE_WRITER_UNITS=(
  eimemory-real-effect.timer
  eimemory-real-effect.service
  eimemory-l1-extract.timer
  eimemory-l1-extract.service
  eimemory-l5-effect-review.timer
  eimemory-l5-effect-review.service
  eimemory-vector-sync.timer
  eimemory-vector-sync.service
  eimemory-backup.timer
  eimemory-backup.service
  eimemory-code-implementation-refresh.timer
  eimemory-nightly.timer
  eimemory-learn-watch.timer
  eimemory-learn-think.timer
  eimemory-learn-dashboard.timer
  eimemory-audit-verify.timer
  eimemory-timer-monitor.timer
  eimemory-experience-autopromote.timer
  openclaw-loop-watch.timer
  openclaw-loop-compact.timer
  eimemory-release-closure.service
  eimemory-code-implementation-refresh.service
  eimemory-nightly.service
  eimemory-learn-watch.service
  eimemory-learn-think.service
  eimemory-learn-dashboard.service
  eimemory-audit-verify.service
  eimemory-timer-monitor.service
  eimemory-experience-autopromote.service
  openclaw-loop-watch.service
  openclaw-loop-compact.service
  openclaw-gateway.service
  hermes-gateway.service
  eimemory-rpc.service
)
ACTIVE_STORAGE_WRITER_UNITS=()
LEARNING_TIMER_UNITS=(
  eimemory-real-effect.timer
  eimemory-l1-extract.timer
  eimemory-nightly.timer
  eimemory-learn-watch.timer
  eimemory-learn-think.timer
  eimemory-learn-dashboard.timer
  eimemory-l5-effect-review.timer
  eimemory-audit-verify.timer
  eimemory-timer-monitor.timer
  eimemory-backup.timer
)

_storage_unit_is_active() {
  local unit="$1"
  local status
  if _user_systemctl is-active --quiet "$unit"; then
    return 0
  else
    status=$?
  fi
  # systemd uses 3 for inactive and 4 for unknown. Authorization, D-Bus, and
  # transport failures must not be misclassified as safely stopped.
  if [ "$status" = "3" ] || [ "$status" = "4" ]; then
    local active_state
    active_state="$(_user_systemctl show "$unit" --property=ActiveState --value)" || return 2
    case "$active_state" in
      active|activating|reloading|deactivating) return 0 ;;
      inactive|failed) return 1 ;;
      *) echo "storage_writer_state=failed unit=$unit invalid_state" >&2; return 2 ;;
    esac
  fi
  echo "storage_writer_state=failed unit=$unit status=$status" >&2
  return 2
}

_stop_storage_writers() {
  if [ -z "${DEPLOY_QUIESCE_STARTED_AT:-}" ]; then DEPLOY_QUIESCE_STARTED_AT=$SECONDS; fi
  _deployment_timing writers_stop_started
  if _runtime_manager_enabled; then
    _capture_storage_writers || return $?
    STORAGE_WRITERS_STOPPED=1
    _runtime_manager_phase quiesce || return $?
    echo "storage_writer_stop=complete captured=${#ACTIVE_STORAGE_WRITER_UNITS[@]} manager=${EIMEMORY_CONTROL_PLANE:-system}"
    return 0
  fi
  if [ "$USER_SYSTEMD_ENABLE_SERVICE" != "1" ] || ! command -v systemctl >/dev/null 2>&1; then
    echo "storage_writer_stop=failed systemd_unavailable" >&2
    return 2
  fi
  if ! _capture_storage_writers; then
    echo "storage_writer_capture=failed" >&2
    return 2
  fi
  # Set this before the first stop so cleanup restarts the captured set after a
  # partial stop failure.
  STORAGE_WRITERS_STOPPED=1
  local unit state
  for unit in "${STORAGE_WRITER_UNITS[@]}"; do
    if _storage_unit_is_active "$unit"; then
      state=0
    else
      state=$?
    fi
    if [ "$state" = "0" ]; then
      if [ -n "$EIMEMORY_DEPLOY_FAIL_STORAGE_STOP_UNIT" ] && \
         [ "$EIMEMORY_DEPLOY_FAIL_STORAGE_STOP_UNIT" = "$unit" ]; then
        echo "storage_writer_stop=failed injected_unit=$unit" >&2
        return 98
      fi
      if ! _user_systemctl stop "$unit"; then
        echo "storage_writer_stop=failed unit=$unit" >&2
        return 2
      fi
    elif [ "$state" != "1" ]; then
      return 2
    fi
  done
  for unit in "${STORAGE_WRITER_UNITS[@]}"; do
    if _storage_unit_is_active "$unit"; then
      echo "storage_writer_stop=failed still_active=$unit" >&2
      return 2
    else
      state=$?
      if [ "$state" != "1" ]; then
        return 2
      fi
    fi
  done
  echo "storage_writer_stop=complete captured=${#ACTIVE_STORAGE_WRITER_UNITS[@]}"
}

_capture_storage_writers() {
  if [ "$USER_SYSTEMD_ENABLE_SERVICE" != "1" ] || ! command -v systemctl >/dev/null 2>&1; then
    echo "storage_writer_capture=failed systemd_unavailable" >&2
    return 2
  fi
  if [ "$STORAGE_WRITERS_CAPTURED" != "1" ]; then
    local candidate state
    if [ "$STORAGE_WRITERS_RELOADED" != "1" ]; then
      ACTIVE_STORAGE_WRITER_UNITS=()
    fi
    for candidate in "${STORAGE_WRITER_UNITS[@]}"; do
      if _storage_unit_is_active "$candidate"; then
        state=0
      else
        state=$?
      fi
      case "$state" in
        0)
          if [ "$STORAGE_WRITERS_RELOADED" != "1" ]; then
            ACTIVE_STORAGE_WRITER_UNITS+=("$candidate")
          fi
          ;;
        1) ;;
        *) return 2 ;;
      esac
    done
    STORAGE_WRITERS_CAPTURED=1
    STORAGE_WRITERS_RELOADED=0
  fi
  echo "storage_writer_capture=complete captured=${#ACTIVE_STORAGE_WRITER_UNITS[@]}"
}

_restart_storage_writers() {
  if _runtime_manager_enabled; then
    [ "$STORAGE_WRITERS_STOPPED" = "1" ] || return 0
    _runtime_manager_phase resume || return $?
    STORAGE_WRITERS_STOPPED=0
    echo "storage_writer_restart=complete restored=${#ACTIVE_STORAGE_WRITER_UNITS[@]} manager=${EIMEMORY_CONTROL_PLANE:-system}"
    return 0
  fi
  if [ "$STORAGE_WRITERS_STOPPED" != "1" ]; then
    return 0
  fi
  if [ "$USER_SYSTEMD_ENABLE_SERVICE" != "1" ] || ! command -v systemctl >/dev/null 2>&1; then
    STORAGE_WRITERS_STOPPED=0
    return 0
  fi
  local unit core current_release core_failed=0
  local -a restore_mode=()
  # Captured order is a stop order, not a dependency-safe start order. A
  # monitor may have been active when quiesced; never run it before its APIs.
  for core in eimemory-rpc.service openclaw-gateway.service hermes-gateway.service; do
    for unit in "${ACTIVE_STORAGE_WRITER_UNITS[@]}"; do
      [ "$unit" = "$core" ] || continue
      if ! _user_systemctl start "$unit"; then
        echo "storage_writer_restart=failed unit=$unit" >&2
        core_failed=1
        continue
      fi
      case "$unit" in
        eimemory-rpc.service)
          if ! current_release="$(realpath -e -- "$CURRENT_LINK")"; then
            core_failed=1
            continue
          fi
          # During rollback the current release is the prior commit, not COMMIT.
          # Record the RPC health verdict but keep restoring the messaging
          # gateway; the overall failure still aborts before any background
          # writer or monitor is started on this release (fail-closed).
          if ! _verify_release_health "$current_release" "${current_release##*/}"; then
            echo "storage_writer_restart=rpc_health_failed unit=eimemory-rpc.service" >&2
            core_failed=1
          fi
          ;;
        openclaw-gateway.service) _wait_openclaw_gateway_ready || core_failed=1 ;;
      esac
    done
  done
  if [ "$core_failed" = 1 ]; then
    echo "storage_writer_restart=failed step=core_readiness" >&2
    return 2
  fi
  # Direct recovery/cleanup can inherit a paused receipt watcher. The monitor
  # checks it too; restore this dependency before dispatching any background job.
  for unit in "${ACTIVE_STORAGE_WRITER_UNITS[@]}"; do
    case "$unit" in
      eimemory-timer-monitor.service|eimemory-timer-monitor.timer)
        _resume_release_closure_reconcile || return 2
        break ;;
    esac
  done
  for unit in "${ACTIVE_STORAGE_WRITER_UNITS[@]}"; do
    case "$unit" in
      eimemory-rpc.service|openclaw-gateway.service|hermes-gateway.service|eimemory-timer-monitor.service|eimemory-timer-monitor.timer) continue ;;
    esac
    # Captured oneshot jobs (nightly, learn-think, ...) start --no-block: a
    # blocking start made the deploy wait on, and fail with, the job's own
    # business outcome, then roll the storage snapshot back over later writes.
    restore_mode=()
    case "$unit" in
      *.service)
        [ "$(_user_systemctl show -p Type --value "$unit" 2>/dev/null || true)" = oneshot ] \
          && restore_mode=(--no-block) ;;
    esac
    if ! _user_systemctl start "${restore_mode[@]}" "$unit"; then
      echo "storage_writer_restart=failed unit=$unit" >&2
      return 2
    fi
  done
  # A persistent monitor timer can dispatch immediately, so both monitor units
  # must wait until every captured unit they inspect has been restored.
  for unit in "${ACTIVE_STORAGE_WRITER_UNITS[@]}"; do
    case "$unit" in
      eimemory-timer-monitor.service|eimemory-timer-monitor.timer)
        if ! _user_systemctl start "$unit"; then
          echo "storage_writer_restart=failed unit=$unit" >&2
          return 2
        fi ;;
    esac
  done
  STORAGE_WRITERS_STOPPED=0
  echo "storage_writer_restart=complete restored=${#ACTIVE_STORAGE_WRITER_UNITS[@]}"
}

_install_storage_release_transaction_helper() {
  local helper_source="$REPO_DIR/deploy/storage_release_transaction.py"
  if [ ! -f "$helper_source" ] || [ -L "$helper_source" ]; then
    echo "storage_release_transaction=failed helper_source_missing" >&2
    return 2
  fi
  "$PYTHON_BIN" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" - "$REPO_DIR" "$helper_source" "$INSTALL_ROOT" \
    "$STORAGE_TRANSACTION_LIBEXEC" <<'PY'
from pathlib import Path
import os
import sys

repo, source, install_root, libexec = map(Path, sys.argv[1:])
for label, path in (("repository", repo), ("install root", install_root)):
    if path.resolve(True) != Path(os.path.abspath(path)):
        raise SystemExit(f"storage release transaction {label} traverses a symlink")
if source.resolve(True) != Path(os.path.abspath(source)) or source.parent != repo / "deploy":
    raise SystemExit("storage release transaction helper source is not trusted")
try:
    libexec.relative_to(install_root)
except ValueError as exc:
    raise SystemExit("storage release transaction libexec escapes install root") from exc
if not libexec.parent.is_dir() or libexec.parent.resolve(True) != Path(os.path.abspath(libexec.parent)):
    raise SystemExit("storage release transaction libexec parent is not trusted")
libexec.mkdir(mode=0o755, exist_ok=True)
if not libexec.is_dir() or libexec.resolve(True) != Path(os.path.abspath(libexec)):
    raise SystemExit("storage release transaction libexec traverses a symlink")
PY
  mkdir -p "$STORAGE_TRANSACTION_LIBEXEC"
  chmod 0755 "$STORAGE_TRANSACTION_LIBEXEC"
  local staged_helper
  staged_helper="$(mktemp "$STORAGE_TRANSACTION_LIBEXEC/.storage-release-transaction-XXXXXXXX")"
  if ! install -m 0755 "$helper_source" "$staged_helper"; then
    rm -f "$staged_helper"
    return 2
  fi
  if [ -L "$STORAGE_TRANSACTION_HELPER" ]; then
    rm -f "$staged_helper"
    echo "storage_release_transaction=failed helper_target_symlink" >&2
    return 2
  fi
  mv -Tf "$staged_helper" "$STORAGE_TRANSACTION_HELPER"
  "$PYTHON_BIN" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" "$STORAGE_TRANSACTION_HELPER" fsync-path \
    --path "$STORAGE_TRANSACTION_HELPER" --boundary "$INSTALL_ROOT"
}

_acquire_storage_deploy_lock() {
  case "$(uname -s 2>/dev/null || true)" in
    MINGW*|MSYS*)
      echo "storage_deploy_lock=skipped non_posix_test_runtime" >&2
      return
      ;;
  esac
  local lock_parent resolved_parent lexical_parent holder_output_fd holder_status
  lock_parent="$(dirname "$STORAGE_DEPLOY_LOCK_PATH")"
  if ! resolved_parent="$(realpath -e -- "$lock_parent")" || \
     ! lexical_parent="$(realpath -m -s -- "$lock_parent")" || \
     [ "$resolved_parent" != "$lexical_parent" ]; then
    echo "storage_deploy_lock=failed ancestor_symlink" >&2
    return 2
  fi
  if [ -L "$STORAGE_DEPLOY_LOCK_PATH" ]; then
    echo "storage_deploy_lock=failed symlink" >&2
    return 2
  fi
  coproc EIMEMORY_STORAGE_DEPLOY_HOLDER {
    exec "$PYTHON_BIN" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" \
      "$REPO_DIR/deploy/hold_parent_bound_lock.py" \
      --path "$STORAGE_DEPLOY_LOCK_PATH" --parent-pid "$$" \
      --label storage_deploy_lock
  }
  STORAGE_DEPLOY_HOLDER_PID="$EIMEMORY_STORAGE_DEPLOY_HOLDER_PID"
  holder_output_fd="${EIMEMORY_STORAGE_DEPLOY_HOLDER[0]}"
  if ! IFS= read -r -t 10 holder_status <&"$holder_output_fd"; then
    holder_status="storage_deploy_lock=failed holder_unavailable"
  fi
  if [ "$holder_status" != "storage_deploy_lock=ready" ]; then
    kill "$STORAGE_DEPLOY_HOLDER_PID" >/dev/null 2>&1 || true
    wait "$STORAGE_DEPLOY_HOLDER_PID" >/dev/null 2>&1 || true
    exec {holder_output_fd}<&-
    if [ "$holder_status" = "storage_deploy_lock=contended" ]; then
      echo "storage_deploy_lock=contended" >&2
      return 73
    fi
    echo "storage_deploy_lock=failed holder_unavailable" >&2
    return 2
  fi
  exec {holder_output_fd}<&-
  echo "storage_deploy_lock=acquired"
}

_release_storage_deploy_lock() {
  if [ -z "${STORAGE_DEPLOY_HOLDER_PID:-}" ]; then
    return
  fi
  kill "$STORAGE_DEPLOY_HOLDER_PID" >/dev/null 2>&1 || true
  wait "$STORAGE_DEPLOY_HOLDER_PID" >/dev/null 2>&1 || true
  STORAGE_DEPLOY_HOLDER_PID=""
  echo "storage_deploy_lock=released"
}

_acquire_candidate_validation_lock() {
  local lock_parent resolved_parent holder_output_fd holder_status
  if [ -n "${CANDIDATE_VALIDATION_HOLDER_PID:-}" ] && \
     kill -0 "$CANDIDATE_VALIDATION_HOLDER_PID" 2>/dev/null; then
    return
  fi
  if [[ "$CANDIDATE_VALIDATION_LOCK_PATH" != /* ]]; then
    echo "candidate_validation_lock=failed non_absolute" >&2
    return 2
  fi
  lock_parent="$(dirname "$CANDIDATE_VALIDATION_LOCK_PATH")"
  if ! resolved_parent="$(realpath -e -- "$lock_parent")" || \
     [ "$resolved_parent" != "$(realpath -e -- "$INSTALL_ROOT")" ]; then
    echo "candidate_validation_lock=failed parent" >&2
    return 2
  fi
  coproc EIMEMORY_CANDIDATE_VALIDATION_HOLDER {
    exec "$PYTHON_BIN" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" \
      "$RELEASE_DIR/deploy/hold_parent_bound_lock.py" \
      --path "$CANDIDATE_VALIDATION_LOCK_PATH" --parent-pid "$$" \
      --label candidate_validation_lock
  }
  CANDIDATE_VALIDATION_HOLDER_PID="$EIMEMORY_CANDIDATE_VALIDATION_HOLDER_PID"
  holder_output_fd="${EIMEMORY_CANDIDATE_VALIDATION_HOLDER[0]}"
  if ! IFS= read -r -t 10 holder_status <&"$holder_output_fd" || \
     [ "$holder_status" != "candidate_validation_lock=ready" ]; then
    kill "$CANDIDATE_VALIDATION_HOLDER_PID" >/dev/null 2>&1 || true
    wait "$CANDIDATE_VALIDATION_HOLDER_PID" >/dev/null 2>&1 || true
    echo "candidate_validation_lock=failed holder_unavailable" >&2
    return 2
  fi
  exec {holder_output_fd}<&-
  echo "candidate_validation_lock=acquired"
}

_release_candidate_validation_lock() {
  if [ -z "${CANDIDATE_VALIDATION_HOLDER_PID:-}" ]; then
    return
  fi
  kill "$CANDIDATE_VALIDATION_HOLDER_PID" >/dev/null 2>&1 || true
  wait "$CANDIDATE_VALIDATION_HOLDER_PID" >/dev/null 2>&1 || true
  CANDIDATE_VALIDATION_HOLDER_PID=""
  echo "candidate_validation_lock=released"
}

_install_storage_release_guards() {
  if _runtime_manager_enabled; then
    _install_storage_release_transaction_helper || return $?
    # The root-reviewed PID1 template has the same fixed storage ExecCondition.
    _runtime_manager_control inventory >/dev/null || return $?
    echo "storage_release_guard=registered manager=${EIMEMORY_CONTROL_PLANE:-system}"
    return 0
  fi
  _install_storage_release_transaction_helper
  if ! command -v systemctl >/dev/null 2>&1; then
    return
  fi
  if [ "$(id -u)" -eq 0 ]; then
    "$PYTHON_BIN" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" "$REPO_DIR/deploy/install_managed_systemd_dropin.py" \
      --source "$REPO_DIR/deploy/systemd/eimemory-storage-release-guard.conf" \
      --target "$SYSTEM_RPC_DROPIN_DIR/05-eimemory-storage-release-guard.conf" \
      --root "$SYSTEM_SYSTEMD_DIR" --owner-uid 0 \
      --render-storage-transaction-python "$PYTHON_BIN" \
      --render-storage-transaction-helper "$STORAGE_TRANSACTION_HELPER" \
      --render-storage-transaction-marker "$STORAGE_TRANSACTION_MARKER"
    "$PYTHON_BIN" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" "$STORAGE_TRANSACTION_HELPER" fsync-path \
      --path "$SYSTEM_RPC_DROPIN_DIR/05-eimemory-storage-release-guard.conf" \
      --boundary "$SYSTEM_SYSTEMD_DIR"
    systemctl daemon-reload
  fi
  if [ "$USER_SYSTEMD_ENABLE_SERVICE" != "1" ]; then
    return 0
  fi
  _run_as_service_user mkdir -p "$USER_SYSTEMD_DIR"
  local service_uid unit
  service_uid="$(id -u "$SERVICE_USER")"
  local discovered_output=""
  if ! discovered_output="$(_run_as_service_user bash -s -- "$USER_SYSTEMD_DIR" < "$REPO_DIR/deploy/discover_python_runtime_units.sh")"; then
    echo "Unable to discover storage runtime systemd units" >&2
    return 2
  fi
  declare -A guard_units=()
  while IFS= read -r unit; do
    if [[ "$unit" =~ ^[A-Za-z0-9_.@-]+\.service$ ]]; then
      guard_units["$unit"]=1
    fi
  done <<< "$discovered_output"
  for unit in "${STORAGE_WRITER_UNITS[@]}"; do
    if [[ "$unit" == *.service ]]; then
      # Still guard every existing/discovered writer, even an unmanaged one;
      # do not create OpenClaw unit stubs on a standalone installation.
      if _is_unselected_openclaw_unit "$unit" && \
         ! _user_systemctl cat "$unit" >/dev/null 2>&1; then
        continue
      fi
      guard_units["$unit"]=1
    fi
  done
  for unit in "${!guard_units[@]}"; do
    # External gateways own their startup. Only eiMemory processes receive
    # the storage transaction guard; gateway memory calls use the RPC fence.
    case "$unit" in
      *-gateway.service|hermes-gateway-*.service) continue ;;
    esac
    "$PYTHON_BIN" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" "$REPO_DIR/deploy/install_managed_systemd_dropin.py" \
      --source "$REPO_DIR/deploy/systemd/eimemory-storage-release-guard.conf" \
      --target "$USER_SYSTEMD_DIR/$unit.d/05-eimemory-storage-release-guard.conf" \
      --root "$USER_SYSTEMD_DIR" --owner-uid "$service_uid" \
      --render-storage-transaction-python "$PYTHON_BIN" \
      --render-storage-transaction-helper "$STORAGE_TRANSACTION_HELPER" \
      --render-storage-transaction-marker "$STORAGE_TRANSACTION_MARKER"
    "$PYTHON_BIN" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" "$STORAGE_TRANSACTION_HELPER" fsync-path \
      --path "$USER_SYSTEMD_DIR/$unit.d/05-eimemory-storage-release-guard.conf" \
      --boundary "$SERVICE_HOME"
  done
  _user_systemctl daemon-reload
  echo "storage_release_guard=installed units=${#guard_units[@]}"
}

_begin_storage_release_transaction() {
  local active_args=() unit
  for unit in "${ACTIVE_STORAGE_WRITER_UNITS[@]}"; do
    active_args+=(--active-unit "$unit")
  done
  if ! "$PYTHON_BIN" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" "$STORAGE_TRANSACTION_HELPER" begin \
    --marker "$STORAGE_TRANSACTION_MARKER" \
    --prior-commit "$PREVIOUS_COMMIT" --candidate-commit "$COMMIT" \
    --current-link "$CURRENT_LINK" --attempt-id "$STORAGE_ATTEMPT_ID" \
    --deployment-lock-path "$STORAGE_DEPLOY_LOCK_PATH" \
    --candidate-validation-lock-path "$CANDIDATE_VALIDATION_LOCK_PATH" \
    --snapshot-dir "$STORAGE_SNAPSHOT_DIR" "${active_args[@]}" >/dev/null; then
    echo "storage_release_transaction=failed begin" >&2
    return 2
  fi
  STORAGE_TRANSACTION_ACTIVE=1
}

_update_storage_release_transaction() {
  local phase="$1"
  local destructive="${2:-}"
  local vacuum_backup="${3:-}"
  local args=(update --marker "$STORAGE_TRANSACTION_MARKER" \
    --attempt-id "$STORAGE_ATTEMPT_ID" --phase "$phase")
  if [ -n "$STORAGE_SNAPSHOT_MANIFEST_SHA256" ]; then
    args+=(--snapshot-manifest-sha256 "$STORAGE_SNAPSHOT_MANIFEST_SHA256")
  fi
  if [ -n "$destructive" ]; then
    args+=(--storage-destructive "$destructive")
  fi
  if [ -n "$vacuum_backup" ]; then
    args+=(--vacuum-backup-path "$vacuum_backup")
  fi
  "$PYTHON_BIN" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" "$STORAGE_TRANSACTION_HELPER" "${args[@]}" >/dev/null
}

_clear_storage_release_transaction() {
  if ! "$PYTHON_BIN" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" "$STORAGE_TRANSACTION_HELPER" clear \
    --marker "$STORAGE_TRANSACTION_MARKER" --attempt-id "$STORAGE_ATTEMPT_ID"; then
    echo "storage_release_transaction=failed clear" >&2
    return 2
  fi
  STORAGE_TRANSACTION_ACTIVE=0
}

_load_storage_release_transaction() {
  local transaction_json
  transaction_json="$("$PYTHON_BIN" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" "$STORAGE_TRANSACTION_HELPER" show \
    --marker "$STORAGE_TRANSACTION_MARKER")"
  mapfile -t STORAGE_TRANSACTION_FIELDS < <(printf '%s' "$transaction_json" | \
    "$PYTHON_BIN" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" -c \
      'import json,sys; p=json.load(sys.stdin); print(p["attempt_id"]); print(p["candidate_commit"]); print(p["prior_commit"]); print(p["snapshot_dir"]); print(p["snapshot_manifest_sha256"]); print(p.get("vacuum_backup_path") or ""); print(p["current_link"]); print(p["phase"])')
  if [ "${#STORAGE_TRANSACTION_FIELDS[@]}" -ne 8 ]; then
    echo "storage_release_transaction=failed invalid_fields" >&2
    return 2
  fi
  STORAGE_ATTEMPT_ID="${STORAGE_TRANSACTION_FIELDS[0]}"
  STORAGE_TRANSACTION_CANDIDATE_COMMIT="${STORAGE_TRANSACTION_FIELDS[1]}"
  STORAGE_TRANSACTION_PRIOR_COMMIT="${STORAGE_TRANSACTION_FIELDS[2]}"
  STORAGE_SNAPSHOT_DIR="${STORAGE_TRANSACTION_FIELDS[3]}"
  STORAGE_SNAPSHOT_MANIFEST_SHA256="${STORAGE_TRANSACTION_FIELDS[4]}"
  STORAGE_VACUUM_BACKUP="${STORAGE_TRANSACTION_FIELDS[5]}"
  STORAGE_TRANSACTION_CURRENT_LINK="${STORAGE_TRANSACTION_FIELDS[6]}"
  STORAGE_TRANSACTION_PHASE="${STORAGE_TRANSACTION_FIELDS[7]}"
  mapfile -t ACTIVE_STORAGE_WRITER_UNITS < <(
    "$PYTHON_BIN" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" "$STORAGE_TRANSACTION_HELPER" active-units \
      --marker "$STORAGE_TRANSACTION_MARKER"
  )
  STORAGE_WRITERS_CAPTURED=0
  STORAGE_WRITERS_RELOADED=1
  STORAGE_WRITERS_STOPPED=0
  STORAGE_TRANSACTION_ACTIVE=1
}

_fsync_install_root() {
  "$PYTHON_BIN" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" - "$INSTALL_ROOT" <<'PY'
import os
import sys

path = sys.argv[1]
if os.name == "posix":
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
PY
}

_reset_storage_transaction_state() {
  STORAGE_TRANSACTION_ACTIVE=0
  STORAGE_SNAPSHOT_READY=0
  STORAGE_RESTORED=0
  STORAGE_SNAPSHOT_MANIFEST_SHA256=""
  STORAGE_VACUUM_BACKUP=""
  STORAGE_WRITERS_CAPTURED=0
  STORAGE_WRITERS_STOPPED=0
  STORAGE_WRITERS_RELOADED=0
  ACTIVE_STORAGE_WRITER_UNITS=()
}

_reconcile_interrupted_storage_release() {
  if [ ! -e "$STORAGE_TRANSACTION_MARKER" ] && \
     [ ! -L "$STORAGE_TRANSACTION_MARKER" ] && \
     [ ! -e "$STORAGE_TRANSACTION_CLEARING" ] && \
     [ ! -L "$STORAGE_TRANSACTION_CLEARING" ] && \
     [ ! -e "$STORAGE_TRANSACTION_RECOVERY" ] && \
     [ ! -L "$STORAGE_TRANSACTION_RECOVERY" ]; then
    return
  fi
  _load_storage_release_transaction
  if [ "$STORAGE_TRANSACTION_CURRENT_LINK" != "$CURRENT_LINK" ] || \
     [ "$STORAGE_TRANSACTION_CANDIDATE_COMMIT" != "$COMMIT" ]; then
    echo "storage_release_reconcile=failed transaction_binding_mismatch" >&2
    return 2
  fi
  if [ ! -d "$RELEASE_DIR" ] || [ -L "$RELEASE_DIR" ]; then
    echo "storage_release_reconcile=failed candidate_release_missing" >&2
    return 2
  fi
  local current_target current_commit migrations_complete=0 action
  local expected_commit expected_release
  _retire_system_rpc_unit
  _stop_storage_writers
  if current_target="$(realpath -e -- "$CURRENT_LINK" 2>/dev/null)"; then
    current_commit="$(basename "$current_target")"
  elif [ ! -e "$CURRENT_LINK" ] && [ ! -L "$CURRENT_LINK" ] && [ ! -d "$CURRENT_LINK" ]; then
    expected_commit="$("$PYTHON_BIN" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" "$STORAGE_TRANSACTION_HELPER" expected-current \
      --marker "$STORAGE_TRANSACTION_MARKER")"
    if [ "$expected_commit" = "$STORAGE_TRANSACTION_CANDIDATE_COMMIT" ]; then
      expected_release="$RELEASE_DIR"
    elif [ "$expected_commit" = "$STORAGE_TRANSACTION_PRIOR_COMMIT" ]; then
      expected_release="$INSTALL_ROOT/releases/$STORAGE_TRANSACTION_PRIOR_COMMIT"
    else
      echo "storage_release_reconcile=failed expected_current_unbound" >&2
      return 2
    fi
    if [ ! -d "$expected_release" ] || [ -L "$expected_release" ]; then
      echo "storage_release_reconcile=failed expected_release_missing" >&2
      return 2
    fi
    ln -sfn "$expected_release" "$CURRENT_LINK.next"
    mv -Tf "$CURRENT_LINK.next" "$CURRENT_LINK"
    _fsync_install_root
    current_target="$expected_release"
    current_commit="$expected_commit"
    echo "storage_release_reconcile=recreated_missing_current commit=$current_commit"
  else
    echo "storage_release_reconcile=failed current_dangling_or_ambiguous" >&2
    return 2
  fi
  if [ "$current_commit" = "$STORAGE_TRANSACTION_CANDIDATE_COMMIT" ]; then
    migrations_complete=1
  fi
  action="$("$PYTHON_BIN" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" "$STORAGE_TRANSACTION_HELPER" classify \
    --marker "$STORAGE_TRANSACTION_MARKER" --current-commit "$current_commit" \
    --migrations-complete "$migrations_complete")"
  case "$action" in
    clear_prior)
      _clear_storage_release_transaction
      _restart_storage_writers
      _reset_storage_transaction_state
      echo "storage_release_reconcile=cleared_safe_prior"
      ;;
    finalize_candidate)
      _cleanup_storage_vacuum_backup
      _clear_storage_release_transaction
      _restart_storage_writers
      _reset_storage_transaction_state
      echo "storage_release_reconcile=finalized_validated_candidate"
      ;;
    finalize_rollback)
      _clear_storage_release_transaction
      _restart_storage_writers
      _reset_storage_transaction_state
      echo "storage_release_reconcile=finalized_completed_rollback"
      ;;
    restore_prior|resume_rollback|resume_rollback_validation)
      PREVIOUS_COMMIT="$STORAGE_TRANSACTION_PRIOR_COMMIT"
      PREVIOUS_CURRENT="$INSTALL_ROOT/releases/$PREVIOUS_COMMIT"
      if [ ! -d "$PREVIOUS_CURRENT" ] || [ -L "$PREVIOUS_CURRENT" ]; then
        echo "storage_release_reconcile=failed prior_release_missing" >&2
        return 2
      fi
      CURRENT_SWITCHED=1
      if [ -n "$STORAGE_SNAPSHOT_MANIFEST_SHA256" ]; then
        STORAGE_SNAPSHOT_READY=1
      fi
      if [ "$action" = "resume_rollback_validation" ]; then
        _rollback_current_release resume_validation
      else
        _rollback_current_release
      fi
      _reset_storage_transaction_state
      CURRENT_SWITCHED=0
      echo "storage_release_reconcile=resumed_and_validated_rollback"
      ;;
    *)
      echo "storage_release_reconcile=failed unknown_action" >&2
      return 2
      ;;
  esac
}

_storage_release_action() {
  local action="$1"
  shift
  if [ ! -x "$RELEASE_DIR/.venv/bin/python" ]; then
    echo "storage_release_action=failed candidate_python_unavailable" >&2
    return 2
  fi
  _run_as_service_user env EIMEMORY_ROOT="$EIMEMORY_ROOT" \
    "$RELEASE_DIR/.venv/bin/python" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" \
      "$RELEASE_DIR/deploy/migrate_storage_release.py" "$action" \
      --root "$EIMEMORY_ROOT" \
      --snapshot-root "$EIMEMORY_STORAGE_SNAPSHOT_ROOT" \
      --snapshot-dir "$STORAGE_SNAPSHOT_DIR" \
      --candidate-commit "$COMMIT" \
      --attempt-id "$STORAGE_ATTEMPT_ID" \
      --snapshot-manifest-sha256 "$STORAGE_SNAPSHOT_MANIFEST_SHA256" \
      --batch-size "$EIMEMORY_STORAGE_BATCH_SIZE" \
      --max-batches "$EIMEMORY_STORAGE_MAX_BATCHES" \
      --max-seconds "$EIMEMORY_STORAGE_MAX_SECONDS" \
      "$@"
}

_prepare_storage_for_release() {
  if [ ! -f "$EIMEMORY_ROOT/state/eimemory.sqlite" ]; then
    echo "storage_release_migration=skipped database_missing"
    return
  fi
  local needs_report storage_needed
  needs_report="$(_storage_release_action needs)"
  printf '%s\n' "$needs_report"
  storage_needed="$(printf '%s' "$needs_report" | \
    "$RELEASE_DIR/.venv/bin/python" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" -c \
      'import json,sys; print("1" if json.load(sys.stdin).get("needed") is True else "0")')"
  if [ "$EIMEMORY_STORAGE_MIGRATION" != "1" ]; then
    if [ "$storage_needed" = "1" ]; then
      echo "storage_release_migration=blocked disabled_with_pending_migrations" >&2
      return 2
    fi
    echo "storage_release_migration=disabled no_pending_migrations"
    storage_needed=0
  fi
  if [ "$storage_needed" != "1" ]; then
    STORAGE_MIGRATION_REQUIRED=0
    # Candidate services and release-owned bootstraps can mutate durable
    # capability/runtime state even when the SQLite schema is current. Keep
    # those writes inside the same recoverable snapshot boundary as migrations.
    echo "storage_release_snapshot=required code_only"
  else
    STORAGE_MIGRATION_REQUIRED=1
  fi
  if [ ! -d "$EIMEMORY_STORAGE_SNAPSHOT_ROOT" ] || [ -L "$EIMEMORY_STORAGE_SNAPSHOT_ROOT" ]; then
    echo "storage_release_migration=failed unsafe_snapshot_root" >&2
    return 2
  fi
  if ! _capture_storage_writers; then
    echo "storage_writer_capture=failed before_transaction" >&2
    return 2
  fi
  if ! _retire_system_rpc_unit; then
    echo "legacy_system_rpc=failed before_storage_marker" >&2
    return 2
  fi
  if ! _begin_storage_release_transaction; then
    return 2
  fi
  _stop_storage_writers
  _update_storage_release_transaction writers_stopped
  _deployment_timing writers_stopped
  _maybe_fail_stage storage_writer_stop
  _storage_release_action preflight
  _maybe_fail_stage storage_preflight
  local snapshot_report
  if ! snapshot_report="$(_storage_release_action snapshot)"; then
    printf '%s\n' "$snapshot_report" >&2
    echo "storage_release_snapshot=failed" >&2
    return 2
  fi
  printf '%s\n' "$snapshot_report"
  _deployment_timing storage_snapshot_ready
  STORAGE_SNAPSHOT_MANIFEST_SHA256="$(printf '%s' "$snapshot_report" | \
    "$RELEASE_DIR/.venv/bin/python" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" -c \
      'import json,re,sys; value=str(json.load(sys.stdin).get("manifest_sha256") or ""); sys.exit(2) if re.fullmatch(r"[0-9a-f]{64}", value) is None else print(value)')"
  # The snapshot operation itself is read-only against live storage. Arm the
  # rollback trap only after its immutable identity has been parsed safely.
  STORAGE_SNAPSHOT_READY=1
  _update_storage_release_transaction snapshot_ready
  _maybe_fail_stage storage_snapshot
  if [ "$STORAGE_MIGRATION_REQUIRED" != "1" ]; then
    echo "storage_release_migration=skipped no_pending_migrations"
    return
  fi
  _update_storage_release_transaction storage_destructive 1
  _storage_release_action migrate
  _deployment_timing storage_migration_complete
  _update_storage_release_transaction storage_migrated 1
  _maybe_fail_stage storage_migrate
  local vacuum_report
  vacuum_report="$(_storage_release_action vacuum)"
  printf '%s\n' "$vacuum_report"
  _deployment_timing storage_vacuum_complete
  STORAGE_VACUUM_BACKUP="$(printf '%s' "$vacuum_report" | \
    "$RELEASE_DIR/.venv/bin/python" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" -c \
      'import json,sys; print(str(json.load(sys.stdin).get("backup_path") or ""))')"
  _update_storage_release_transaction vacuum_complete 1 "$STORAGE_VACUUM_BACKUP"
  _maybe_fail_stage storage_vacuum
  _storage_release_action status
  _maybe_fail_stage storage_status
}

_restore_storage_snapshot() {
  if [ "$STORAGE_SNAPSHOT_READY" != "1" ] || [ "$STORAGE_RESTORED" = "1" ]; then
    return
  fi
  _storage_release_action restore || return $?
  STORAGE_RESTORED=1
  echo "storage_snapshot_restore=complete snapshot=$STORAGE_SNAPSHOT_DIR" >&2
}

_cleanup_storage_vacuum_backup() {
  if [ -z "$STORAGE_VACUUM_BACKUP" ]; then
    return
  fi
  _storage_release_action cleanup-vacuum --backup-path "$STORAGE_VACUUM_BACKUP" || return $?
  STORAGE_VACUUM_BACKUP=""
}

_prune_storage_snapshots() {
  if [ "$STORAGE_SNAPSHOT_READY" != "1" ] || \
     [ ! -d "$EIMEMORY_STORAGE_SNAPSHOT_ROOT" ] || \
     [ ! -f "$EIMEMORY_ROOT/state/eimemory.sqlite" ]; then
    return
  fi
  _storage_release_action prune-snapshots \
    --retain-snapshots "$EIMEMORY_STORAGE_SNAPSHOT_RETENTION"
}

_maybe_fail_stage() {
  local stage="$1"
  if [ -n "$EIMEMORY_DEPLOY_FAIL_STAGE" ] && [ "$EIMEMORY_DEPLOY_FAIL_STAGE" = "$stage" ]; then
    echo "injected_post_switch_failure=$stage" >&2
    return 97
  fi
  return 0
}

_deployment_timing() {
  local phase="$1" now=$SECONDS quiesce=0
  if [ -n "${DEPLOY_QUIESCE_STARTED_AT:-}" ]; then
    quiesce=$((now - DEPLOY_QUIESCE_STARTED_AT))
  fi
  echo "deployment_timing phase=$phase elapsed_seconds=$((now - ${DEPLOY_TIMING_LAST_AT:-$now})) quiesce_elapsed_seconds=$quiesce"
  DEPLOY_TIMING_LAST_AT=$now
}

_release_version() {
  local target_release="$1"
  "$PYTHON_BIN" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" -c \
    'import pathlib, sys, tomllib; print(tomllib.loads(pathlib.Path(sys.argv[1]).read_text(encoding="utf-8"))["project"]["version"])' \
    "$target_release/pyproject.toml"
}

_inspect_openclaw_plugin_runtime() {
  if ! _openclaw_is_enabled; then return 0; fi
  local target_release="${1:-$RELEASE_DIR}"
  local verifier_release="${2:-$target_release}"
  local allow_legacy_runtime="${3:-0}"
  if [ ! -x "$OPENCLAW_BIN" ]; then
    echo "openclaw_plugin_runtime_inspect=failed binary_not_found" >&2
    return 2
  fi
  local inspect_json
  local legacy_arg=()
  if [ "$allow_legacy_runtime" = "1" ]; then
    legacy_arg=(--allow-legacy-runtime)
  fi
  inspect_json="$(_run_as_service_user env HOME="$SERVICE_HOME" OPENCLAW_CONFIG_PATH="$OPENCLAW_LOOP_CONFIG_PATH" \
    "$OPENCLAW_BIN" plugins inspect eimemory-bridge --runtime --json)"
  printf '%s' "$inspect_json" | \
    "$PYTHON_BIN" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" "$verifier_release/deploy/verify_openclaw_plugin_runtime.py" \
      --expected-root "$target_release/integrations/openclaw/eimemory-bridge" \
      "${legacy_arg[@]}"
}

_install_learning_runtime_policy() {
  if _runtime_manager_enabled; then
    _runtime_manager_control inventory >/dev/null || return $?
    return 0
  fi
  local target_release="${1:-$RELEASE_DIR}"
  _user_systemctl disable --now eimemory-l5-observation-gate.timer >/dev/null 2>&1 || true
  _user_systemctl stop eimemory-l5-observation-gate.service >/dev/null 2>&1 || true
  _run_as_service_user rm -f \
    "$USER_SYSTEMD_DIR/eimemory-l5-observation-gate.sh" \
    "$USER_SYSTEMD_DIR/eimemory-l5-observation-gate.service" \
    "$USER_SYSTEMD_DIR/eimemory-l5-observation-gate.timer" || return $?
  _run_as_service_user mkdir -p "$USER_SYSTEMD_DIR/eimemory-nightly.service.d" || return $?
  _run_as_service_user rm -f \
    "$USER_SYSTEMD_DIR/eimemory-nightly.service.d/l5-auto-apply.conf" \
    "$USER_SYSTEMD_DIR/eimemory-nightly.service.d/99-disable-auto-promotion.conf" \
    "$USER_SYSTEMD_DIR/eimemory-nightly.service.d/zz-disable-auto-promotion.conf" \
    "$USER_SYSTEMD_DIR/eimemory-nightly.service.d/zz-l5-start-now.conf" || return $?
  _install_as_service_user 0644 \
    "$target_release/deploy/systemd/eimemory-nightly.service" \
    "$USER_SYSTEMD_DIR/eimemory-nightly.service" || return $?
  _install_as_service_user 0644 \
    "$target_release/deploy/systemd/eimemory-nightly.timer" \
    "$USER_SYSTEMD_DIR/eimemory-nightly.timer" || return $?
  _install_as_service_user 0644 \
    "$target_release/deploy/systemd/eimemory-l1-extract.service" \
    "$USER_SYSTEMD_DIR/eimemory-l1-extract.service" || return $?
  _install_as_service_user 0644 \
    "$target_release/deploy/systemd/eimemory-l1-extract.timer" \
    "$USER_SYSTEMD_DIR/eimemory-l1-extract.timer" || return $?
  _install_as_service_user 0644 \
    "$target_release/deploy/systemd/eimemory-learn-watch.service" \
    "$USER_SYSTEMD_DIR/eimemory-learn-watch.service" || return $?
  _install_as_service_user 0644 \
    "$target_release/deploy/systemd/eimemory-real-effect.service" \
    "$USER_SYSTEMD_DIR/eimemory-real-effect.service" || return $?
  _install_as_service_user 0644 \
    "$target_release/deploy/systemd/eimemory-real-effect.timer" \
    "$USER_SYSTEMD_DIR/eimemory-real-effect.timer" || return $?
  _install_as_service_user 0644 \
    "$target_release/deploy/systemd/eimemory-learn-watch.timer" \
    "$USER_SYSTEMD_DIR/eimemory-learn-watch.timer" || return $?
  _install_as_service_user 0644 \
    "$target_release/deploy/systemd/eimemory-learn-think.service" \
    "$USER_SYSTEMD_DIR/eimemory-learn-think.service" || return $?
  _install_as_service_user 0644 \
    "$target_release/deploy/systemd/eimemory-learn-think.timer" \
    "$USER_SYSTEMD_DIR/eimemory-learn-think.timer" || return $?
  _install_as_service_user 0644 \
    "$target_release/deploy/systemd/eimemory-learn-dashboard.service" \
    "$USER_SYSTEMD_DIR/eimemory-learn-dashboard.service" || return $?
  _install_as_service_user 0644 \
    "$target_release/deploy/systemd/eimemory-learn-dashboard.timer" \
    "$USER_SYSTEMD_DIR/eimemory-learn-dashboard.timer" || return $?
  _install_as_service_user 0755 \
    "$target_release/deploy/systemd/eimemory-l5-effect-review.sh" \
    "$USER_SYSTEMD_DIR/eimemory-l5-effect-review.sh" || return $?
  _install_as_service_user 0644 \
    "$target_release/deploy/systemd/eimemory-l5-effect-review.service" \
    "$USER_SYSTEMD_DIR/eimemory-l5-effect-review.service" || return $?
  _install_as_service_user 0644 \
    "$target_release/deploy/systemd/eimemory-l5-effect-review.timer" \
    "$USER_SYSTEMD_DIR/eimemory-l5-effect-review.timer" || return $?
  _install_as_service_user 0644 \
    "$target_release/deploy/systemd/eimemory-audit-verify.service" \
    "$USER_SYSTEMD_DIR/eimemory-audit-verify.service" || return $?
  _install_as_service_user 0644 \
    "$target_release/deploy/systemd/eimemory-audit-verify.timer" \
    "$USER_SYSTEMD_DIR/eimemory-audit-verify.timer" || return $?
  _install_as_service_user 0644 \
    "$target_release/deploy/systemd/eimemory-timer-monitor.service" \
    "$USER_SYSTEMD_DIR/eimemory-timer-monitor.service" || return $?
  _install_as_service_user 0644 \
    "$target_release/deploy/systemd/eimemory-timer-monitor.timer" \
    "$USER_SYSTEMD_DIR/eimemory-timer-monitor.timer" || return $?
  _install_as_service_user 0644 \
    "$target_release/deploy/systemd/eimemory-backup.service" \
    "$USER_SYSTEMD_DIR/eimemory-backup.service" || return $?
  _install_as_service_user 0644 \
    "$target_release/deploy/systemd/eimemory-backup.timer" \
    "$USER_SYSTEMD_DIR/eimemory-backup.timer" || return $?
  _install_as_service_user 0644 \
    "$target_release/deploy/systemd/eimemory-learning-runtime.conf" \
    "$USER_SYSTEMD_DIR/eimemory-nightly.service.d/zz-eimemory-learning-runtime.conf" || return $?
  _user_systemctl daemon-reload || return $?
  local unit
  for unit in "${LEARNING_TIMER_UNITS[@]}"; do
    _user_systemctl enable "$unit" || return $?
  done
  # Metadata installation only persists intent, including on first installs
  # without an existing database/quiescence marker. The normal and recovery
  # paths start managed timers after their current release authority is ready.
}

_start_learning_runtime_timers() {
  if _runtime_manager_enabled; then
    # The exact captured set is restored together by the bridge after commit.
    return 0
  fi
  if [ "$USER_SYSTEMD_ENABLE_SERVICE" != "1" ]; then return 0; fi
  local unit
  for unit in "${LEARNING_TIMER_UNITS[@]}"; do
    _user_systemctl start "$unit" || return $?
  done
}

_install_code_implementation_owner_policy() {
  if _runtime_manager_enabled; then
    _runtime_manager_control inventory >/dev/null || return $?
    return 0
  fi
  local target_release="${1:-$RELEASE_DIR}"
  local service_source="$target_release/deploy/systemd/eimemory-code-implementation-refresh.service"
  local timer_source="$target_release/deploy/systemd/eimemory-code-implementation-refresh.timer"
  if [ "$USER_SYSTEMD_ENABLE_SERVICE" != "1" ] || ! command -v systemctl >/dev/null 2>&1; then
    return 0
  fi

  # Retire the exact temporary Grok owners before enabling the release-owned
  # timer.  Best-effort disablement is followed by removing only their known
  # unit files, preventing two processes from writing the same authority.
  _user_systemctl disable --now eimemory-code-implementation-bringup.service >/dev/null 2>&1 || true
  _user_systemctl disable --now eimemory-code-implementation-advertise.service >/dev/null 2>&1 || true
  _user_systemctl disable --now eimemory-code-implementation-advertise.timer >/dev/null 2>&1 || true
  _run_as_service_user rm -f \
    "$USER_SYSTEMD_DIR/eimemory-code-implementation-bringup.service" \
    "$USER_SYSTEMD_DIR/eimemory-code-implementation-advertise.service" \
    "$USER_SYSTEMD_DIR/eimemory-code-implementation-advertise.timer" || return $?

  # A rollback to a release predating the official owner must retire the new
  # timer instead of leaving a unit that points at an unavailable command.
  if [ ! -f "$service_source" ] || [ -L "$service_source" ] || \
     [ ! -f "$timer_source" ] || [ -L "$timer_source" ]; then
    _user_systemctl disable --now eimemory-code-implementation-refresh.timer >/dev/null 2>&1 || true
    _user_systemctl stop eimemory-code-implementation-refresh.service >/dev/null 2>&1 || true
    _run_as_service_user rm -f \
      "$USER_SYSTEMD_DIR/eimemory-code-implementation-refresh.service" \
      "$USER_SYSTEMD_DIR/eimemory-code-implementation-refresh.timer" \
      "$USER_SYSTEMD_DIR/eimemory-code-implementation-refresh.service.d/90-eimemory-python-runtime.conf" || return $?
    _run_as_service_user rmdir \
      "$USER_SYSTEMD_DIR/eimemory-code-implementation-refresh.service.d" \
      >/dev/null 2>&1 || true
    _user_systemctl daemon-reload || return $?
    echo "code_implementation_owner=retired target_release_without_owner"
    return 0
  fi

  _install_as_service_user 0644 \
    "$target_release/deploy/systemd/eimemory-code-implementation-refresh.service" \
    "$USER_SYSTEMD_DIR/eimemory-code-implementation-refresh.service" || return $?
  _install_as_service_user 0644 \
    "$target_release/deploy/systemd/eimemory-code-implementation-refresh.timer" \
    "$USER_SYSTEMD_DIR/eimemory-code-implementation-refresh.timer" || return $?
  _user_systemctl daemon-reload || return $?
  _user_systemctl enable eimemory-code-implementation-refresh.timer || return $?
}

_start_code_implementation_owner() {
  if _runtime_manager_enabled; then
    # A background provider refresh is a writer, not a pre-commit exception.
    return 0
  fi
  local target_release="${1:-$RELEASE_DIR}"
  if [ "$USER_SYSTEMD_ENABLE_SERVICE" != "1" ] || ! command -v systemctl >/dev/null 2>&1; then
    return 0
  fi
  if [ ! -f "$target_release/deploy/systemd/eimemory-code-implementation-refresh.service" ] || \
     [ ! -f "$target_release/deploy/systemd/eimemory-code-implementation-refresh.timer" ]; then
    echo "code_implementation_owner=skipped target_release_without_owner"
    return 0
  fi
  local current_target
  current_target="$(realpath -e -- "$CURRENT_LINK")"
  if [ "$current_target" != "$(realpath -e -- "$target_release")" ]; then
    echo "code_implementation_owner=failed current_release_mismatch" >&2
    return 2
  fi
  if [ ! -x "$target_release/.venv/bin/eimemory" ]; then
    echo "code_implementation_owner=failed release_cli_unavailable" >&2
    return 2
  fi
  # Hermes health must already have been verified before this helper runs.
  # The oneshot exits non-zero on a lock, registration, or live-health error.
  _user_systemctl start eimemory-code-implementation-refresh.service
  _user_systemctl start eimemory-code-implementation-refresh.timer
  if ! _user_systemctl is-active --quiet eimemory-code-implementation-refresh.timer; then
    echo "code_implementation_owner=failed timer_inactive" >&2
    return 2
  fi
  echo "code_implementation_owner=ready release=$target_release"
}


_refresh_cli_runtime_identity_env() {
  # Ad-hoc doctor/CLI shells inherit tip-identity env files that the managed
  # systemd drop-in refresh does not touch. Update an existing file's commit
  # token only; never create the file or rewrite other keys.
  local target_commit="$1"
  local metadata_release="${2:-$RELEASE_DIR}"
  local -a check_args=()
  if [ "${3:-}" = check ]; then check_args=(--check-only); fi
  local helper="$metadata_release/deploy/refresh_user_control_plane_commit.py"
  local path envdir config_dir
  config_dir="${EIMEMORY_CONFIG_DIR:-}"
  if [ -n "$config_dir" ]; then
    path="$config_dir/runtime.env"
    if [ -e "$path" ] || [ -L "$path" ]; then
      "$PYTHON_BIN" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX"         "$helper" --target "$path" --commit "$target_commit" --env-file --missing-ok         --backup-suffix .bak-release-commit "${check_args[@]}" || return $?
    fi
  fi
  envdir="${XDG_CONFIG_HOME:-$SERVICE_HOME/.config}/environment.d"
  if [ -d "$envdir" ]; then
    for path in "$envdir"/*.conf; do
      [ -e "$path" ] || [ -L "$path" ] || continue
      if grep -Eq '^EIMEMORY_RUNTIME_COMMIT=[0-9a-f]{40}$' "$path" 2>/dev/null; then
        "$PYTHON_BIN" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX"           "$helper" --target "$path" --commit "$target_commit" --env-file --missing-ok           --backup-suffix .bak-release-commit "${check_args[@]}" || return $?
      fi
    done
  fi
}

_user_control_plane_unit_recorded_uninstalled() {
  local runtime_unit="$1" registry
  [ "${EIMEMORY_CONTROL_PLANE:-}" = "user" ] || return 1
  registry="${XDG_CONFIG_HOME:-$SERVICE_HOME/.config}/eimemory/control-plane/runtime-manager.v1.json"
  [ -f "$registry" ] && [ ! -L "$registry" ] || return 1
  "$PYTHON_BIN" -I -B -c 'import json,sys
registry=json.load(open(sys.argv[1],encoding="utf-8"))
units=registry.get("units")
item=units.get(sys.argv[2]) if isinstance(units,dict) else None
sys.exit(0 if isinstance(item,dict) and item.get("installed") is False else 1)' "$registry" "$runtime_unit" 2>/dev/null
}

_refresh_user_control_plane_commit() {
  local runtime_unit="$1"
  local target_commit="$2"
  local metadata_release="${3:-$RELEASE_DIR}"
  local -a check_args=()
  if [ "${4:-}" = check ]; then check_args=(--check-only); fi
  local target="$USER_SYSTEMD_DIR/$runtime_unit.d/zzzzzz-eimemory-user-control-plane.conf"
  if [ ! -e "$target" ] && [ ! -L "$target" ]; then
    # Only eiMemory units and gateways require the user control-plane policy.
    if [ "${EIMEMORY_CONTROL_PLANE:-}" != "user" ]; then return 0; fi
    case "$runtime_unit" in
      eimemory-*.service|*-gateway.service|hermes-gateway-*.service) ;;
      *) return 0 ;;
    esac
    # A current-user enrollment renders the user control-plane policy only for
    # units its registry records as installed. A unit file that exists but is
    # recorded as not installed (for example a disabled optional console) has
    # no policy to refresh; it receives one if it is ever installed. Any other
    # missing policy stays fatal.
    if _user_control_plane_unit_recorded_uninstalled "$runtime_unit"; then
      echo "user_control_plane_commit=skipped_not_installed unit=$runtime_unit"
      return 0
    fi
    echo "user_control_plane_commit=missing unit=$runtime_unit" >&2
    return 2
  fi
  "$PYTHON_BIN" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" \
    "$REPO_DIR/deploy/refresh_user_control_plane_commit.py" \
    --target "$target" --commit "$target_commit" "${check_args[@]}"
}

_preflight_user_control_plane_commits() {
  if _runtime_manager_enabled; then return 0; fi
  if [ "$USER_SYSTEMD_ENABLE_SERVICE" != "1" ] || ! command -v systemctl >/dev/null 2>&1; then
    return 0
  fi
  local units runtime_unit
  units="$(_run_as_service_user bash -s -- "$USER_SYSTEMD_DIR" < "$REPO_DIR/deploy/discover_python_runtime_units.sh")" || return $?
  while IFS= read -r runtime_unit; do
    [ -n "$runtime_unit" ] || continue
    if _is_unselected_openclaw_unit "$runtime_unit"; then continue; fi
    _refresh_user_control_plane_commit "$runtime_unit" "$COMMIT" "$REPO_DIR" check || return $?
  done <<< "$units"
  _refresh_cli_runtime_identity_env "$COMMIT" "$REPO_DIR" check || return $?
  echo "user_control_plane_commit_preflight=passed"
}

_preflight_candidate_runtime_metadata() {
  # Render in a private temporary tree. No live identity, gateway configuration
  # or host compatibility source changes while the prior release is serving.
  local units runtime_unit selected=""
  if ! _runtime_manager_enabled && [ "$USER_SYSTEMD_ENABLE_SERVICE" = "1" ] && \
     command -v systemctl >/dev/null 2>&1; then
    units="$(_run_as_service_user bash -s -- "$USER_SYSTEMD_DIR" < "$REPO_DIR/deploy/discover_python_runtime_units.sh")" || return $?
    while IFS= read -r runtime_unit; do
      [ -n "$runtime_unit" ] || continue
      if _is_unselected_openclaw_unit "$runtime_unit"; then continue; fi
      selected+="$runtime_unit"$'\n'
    done <<< "$units"
    printf '%s' "$selected" | _run_as_service_user "$PYTHON_BIN" -I -B \
      -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" "$REPO_DIR/deploy/preflight_runtime_metadata.py" \
      --controller-root "$REPO_DIR" --release-root "$RELEASE_DIR" --commit "$COMMIT" \
      --releases-root "$INSTALL_ROOT/releases" --systemd-root "$USER_SYSTEMD_DIR" \
      --receipt-env-file "$EVIDENCE_RECEIPT_ENV_FILE" --owner-uid "$(id -u "$SERVICE_USER")" || return $?
  fi
  if _hermes_is_installed; then
    _run_as_service_user "$HERMES_PYTHON" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" \
      "$REPO_DIR/deploy/ensure_hermes_sync_snapshot.py" \
      --hermes-agent-root "$HERMES_HOME_DIR/hermes-agent" || return $?
    _run_as_service_user "$HERMES_PYTHON" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" \
      "$REPO_DIR/deploy/ensure_hermes_profile_boundary.py" \
      --hermes-agent-root "$HERMES_HOME_DIR/hermes-agent" || return $?
    _run_as_service_user env HOME="$SERVICE_HOME" HERMES_HOME="$HERMES_HOME_DIR" \
      "$HERMES_PYTHON" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" \
      "$REPO_DIR/deploy/install_hermes_integration.py" \
      --release-root "$RELEASE_DIR" --hermes-home "$HERMES_HOME_DIR" --check-only || return $?
  fi
  echo "candidate_runtime_metadata_preflight=passed live_metadata_changed=0"
}

_install_current_runtime_metadata() {
  if _runtime_manager_enabled; then
    # Root renders only its reviewed templates; the candidate cannot supply a
    # privileged service, drop-in, command, path or environment to the bridge.
    _runtime_manager_phase publish || return $?
    _install_hermes_integration "$@" || return $?
    return 0
  fi
  local target_release="${1:-$RELEASE_DIR}"
  local target_commit="${2:-$COMMIT}"
  local metadata_release="${3:-$target_release}"
  local allow_hermes_provider_only="${4:-0}"
  if [ "$USER_SYSTEMD_ENABLE_SERVICE" != "1" ] || ! command -v systemctl >/dev/null 2>&1; then
    return 0
  fi
  _run_as_service_user mkdir -p "$USER_SYSTEMD_DIR" || return $?
  # Install before discovery so the worker receives the same immutable runtime
  # identity as RPC. A timer may run with serving disabled; maintenance is opt-in.
  if [ -f "$target_release/deploy/systemd/eimemory-vector-sync.service" ] && \
     [ -f "$target_release/deploy/systemd/eimemory-vector-sync.timer" ]; then
    _install_as_service_user 0644 "$target_release/deploy/systemd/eimemory-vector-sync.service" \
      "$USER_SYSTEMD_DIR/eimemory-vector-sync.service" || return $?
    _install_as_service_user 0644 "$target_release/deploy/systemd/eimemory-vector-sync.timer" \
      "$USER_SYSTEMD_DIR/eimemory-vector-sync.timer" || return $?
    _user_systemctl daemon-reload || return $?
    _user_systemctl enable eimemory-vector-sync.timer || return $?
  else
    _user_systemctl disable --now eimemory-vector-sync.timer >/dev/null 2>&1 || true
    _user_systemctl stop eimemory-vector-sync.service >/dev/null 2>&1 || true
  fi
  SERVICE_UID="$(id -u "$SERVICE_USER")"
  # Recovery must discover the same units as the current controller verifies;
  # an older target release cannot know gateways introduced after its release.
  if ! PYTHON_RUNTIME_UNIT_OUTPUT="$(_run_as_service_user bash -s -- "$USER_SYSTEMD_DIR" < "$metadata_release/deploy/discover_python_runtime_units.sh")"; then
    echo "Unable to discover Python runtime systemd units" >&2
    return 2
  fi
  local runtime_dropin_name retired_runtime_dropin_name
  if ! runtime_dropin_name="$("$PYTHON_BIN" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" \
      "$target_release/deploy/runtime_identity_policy.py" dropin-name)" || \
     [[ ! "$runtime_dropin_name" =~ ^[A-Za-z0-9_.-]+\.conf$ ]]; then
    echo "Unable to resolve the managed runtime identity drop-in" >&2
    return 2
  fi
  case "$runtime_dropin_name" in
    90-eimemory-python-runtime.conf)
      retired_runtime_dropin_name="zzzz-eimemory-python-runtime.conf" ;;
    zzzz-eimemory-python-runtime.conf)
      retired_runtime_dropin_name="90-eimemory-python-runtime.conf" ;;
    *)
      echo "Runtime identity policy selected an unauthorized drop-in name" >&2
      return 2 ;;
  esac
  mapfile -t PYTHON_RUNTIME_UNITS <<< "$PYTHON_RUNTIME_UNIT_OUTPUT"
  for runtime_unit in "${PYTHON_RUNTIME_UNITS[@]}"; do
    if _is_unselected_openclaw_unit "$runtime_unit"; then continue; fi
    "$PYTHON_BIN" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" "$metadata_release/deploy/install_managed_systemd_dropin.py" \
      --source "$metadata_release/deploy/systemd/eimemory-python-runtime.conf" \
      --target "$USER_SYSTEMD_DIR/$runtime_unit.d/$runtime_dropin_name" \
      --retire-target "$USER_SYSTEMD_DIR/$runtime_unit.d/$retired_runtime_dropin_name" \
      --root "$USER_SYSTEMD_DIR" --owner-uid "$SERVICE_UID" --render-commit "$target_commit" \
      --render-releases-root "$INSTALL_ROOT/releases" \
      --render-evidence-receipt-env-file "$EVIDENCE_RECEIPT_ENV_FILE" || return $?
    # The user-control-plane drop-in is lexicographically last and overrides
    # Environment= values from earlier drop-ins. Refresh only its commit token
    # before reload; do not rewrite its sandbox or command policy here.
    _refresh_user_control_plane_commit "$runtime_unit" "$target_commit" "$metadata_release" || return $?
  done
  _refresh_cli_runtime_identity_env "$target_commit" "$metadata_release" || return $?
  _install_as_service_user 0644 \
    "$target_release/deploy/systemd/eimemory-rpc.service" "$USER_SYSTEMD_DIR/eimemory-rpc.service" || return $?
  # Re-render only an existing exact opt-in assignment before RPC is restarted.
  # The controller helper is also used during rollback to an older release.
  _run_as_service_user "$PYTHON_BIN" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" \
    "$metadata_release/deploy/repair_capture_scope_dropin.py" \
    --systemd-root "$USER_SYSTEMD_DIR" || return $?
  _install_learning_runtime_policy "$metadata_release" || return $?
  _install_code_implementation_owner_policy "$target_release" || return $?
  _install_hermes_integration \
    "$target_release" "$target_commit" "$metadata_release" "$allow_hermes_provider_only" || return $?
  _user_systemctl daemon-reload || return $?
  _user_systemctl enable eimemory-rpc.service || return $?
}

_provision_hermes_attestation() {
  if ! _hermes_is_installed; then
    echo "hermes_attestation=skipped hermes_not_installed"
    return
  fi
  "$PYTHON_BIN" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" "$RELEASE_DIR/deploy/ensure_attestation_profile.py" \
    --registry "$HERMES_ATTESTATION_REGISTRY" \
    --hermes-token "$HERMES_ATTESTATION_TOKEN_FILE" \
    --user "$SERVICE_USER" --group "$SERVICE_GROUP"
}

_install_hermes_integration() {
  local target_release="${1:-$RELEASE_DIR}"
  local target_commit="${2:-$COMMIT}"
  local metadata_release="${3:-$target_release}"
  local allow_provider_only="${4:-0}"
  if ! _hermes_is_installed; then
    echo "hermes_integration=skipped hermes_not_installed"
    return
  fi
  # Preserve the committed turn before Hermes queues asynchronous providers.
  # Use the current controller helper for old-release rollback too; it is
  # backwards compatible and refuses an unknown host sync contract.
  _run_as_service_user "$HERMES_PYTHON" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" \
    "$REPO_DIR/deploy/ensure_hermes_sync_snapshot.py" \
    --hermes-agent-root "$HERMES_HOME_DIR/hermes-agent" --apply || return 2
  # The shared host ingress must retain each standalone Feishu profile before
  # admission/session setup, including the four independently launched gateways.
  _run_as_service_user "$HERMES_PYTHON" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" \
    "$REPO_DIR/deploy/ensure_hermes_profile_boundary.py" \
    --hermes-agent-root "$HERMES_HOME_DIR/hermes-agent" --apply || return 2
  local helper_args=(
    --release-root "$target_release" --hermes-home "$HERMES_HOME_DIR"
  )
  if [ "$allow_provider_only" = "1" ]; then
    helper_args+=(--allow-provider-only)
  fi
  _run_as_service_user env HOME="$SERVICE_HOME" HERMES_HOME="$HERMES_HOME_DIR" \
    "$HERMES_PYTHON" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" "$metadata_release/deploy/install_hermes_integration.py" \
      "${helper_args[@]}" || return 2
  if [ "${EIMEMORY_CONTROL_PLANE:-}" = "user" ] && \
     [[ "${EIMEMORY_RUNTIME_TRANSITION_JOB:-}" =~ ^[0-9a-f]{64}$ ]]; then
    # The controller publishes only the gateway's memory environment. Its
    # native command, permissions and service policy remain gateway-owned.
    echo "hermes_unit_metadata=controller_owned"
    return 0
  fi
  if [ "$USER_SYSTEMD_ENABLE_SERVICE" != "1" ] || ! command -v systemctl >/dev/null 2>&1; then
    return 0
  fi
  local service_uid
  service_uid="$(id -u "$SERVICE_USER")"
  local runtime_dropin_name retired_runtime_dropin_name
  if ! runtime_dropin_name="$("$PYTHON_BIN" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" \
      "$target_release/deploy/runtime_identity_policy.py" dropin-name)" || \
     [[ ! "$runtime_dropin_name" =~ ^[A-Za-z0-9_.-]+\.conf$ ]]; then
    echo "Unable to resolve the managed Hermes runtime identity drop-in" >&2
    return 2
  fi
  case "$runtime_dropin_name" in
    90-eimemory-python-runtime.conf)
      retired_runtime_dropin_name="zzzz-eimemory-python-runtime.conf" ;;
    zzzz-eimemory-python-runtime.conf)
      retired_runtime_dropin_name="90-eimemory-python-runtime.conf" ;;
    *)
      echo "Runtime identity policy selected an unauthorized Hermes drop-in name" >&2
      return 2 ;;
  esac
  # Refresh Hermes plus any on-disk colleague *-gateway units so the next
  # deploy cannot leave any discovered agent gateway on a stale identity.
  local gateway_units=(hermes-gateway.service)
  local discovered_gateway=""
  if discovered_gateway="$(_run_as_service_user bash -s -- "$USER_SYSTEMD_DIR" < "$target_release/deploy/discover_python_runtime_units.sh")"; then
    while IFS= read -r unit; do
      case "$unit" in
        hermes-gateway.service|hermes-gateway-*.service|*-gateway.service)
          gateway_units+=("$unit") ;;
      esac
    done <<< "$discovered_gateway"
  fi
  # Deduplicate while preserving order.
  local -A seen_gateway=()
  local unique_gateways=()
  for unit in "${gateway_units[@]}"; do
    if [ -n "${seen_gateway[$unit]:-}" ]; then
      continue
    fi
    seen_gateway["$unit"]=1
    unique_gateways+=("$unit")
  done
  for unit in "${unique_gateways[@]}"; do
    if ! _user_systemctl cat "$unit" >/dev/null 2>&1 &&        [ ! -f "$USER_SYSTEMD_DIR/$unit" ]; then
      continue
    fi
    _run_as_service_user mkdir -p "$USER_SYSTEMD_DIR/$unit.d" || return $?
    "$PYTHON_BIN" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" "$metadata_release/deploy/install_managed_systemd_dropin.py" \
      --source "$metadata_release/deploy/systemd/eimemory-python-runtime.conf" \
      --target "$USER_SYSTEMD_DIR/$unit.d/$runtime_dropin_name" \
      --retire-target "$USER_SYSTEMD_DIR/$unit.d/$retired_runtime_dropin_name" \
      --root "$USER_SYSTEMD_DIR" --owner-uid "$service_uid" --render-commit "$target_commit" \
      --render-releases-root "$INSTALL_ROOT/releases" \
      --render-evidence-receipt-env-file "$EVIDENCE_RECEIPT_ENV_FILE" || return $?
  done
  # The common renderer above supplies the complete memory environment.
  # Do not reinstall the retired gateway command wrapper, umask or startup
  # prerequisites, including while the application rolls back to an old release.
}

_refresh_current_runtime_metadata() {
  if _runtime_manager_enabled; then
    _runtime_manager_phase rollback || return $?
    return 0
  fi
  _install_current_runtime_metadata "$@" || return $?
  if [ "$USER_SYSTEMD_ENABLE_SERVICE" != "1" ] || ! command -v systemctl >/dev/null 2>&1; then
    return 0
  fi
  _user_systemctl restart eimemory-rpc.service
}

_refresh_openclaw_gateway_metadata() {
  if ! _openclaw_is_enabled; then return 0; fi
  local metadata_release="${1:-$RELEASE_DIR}"
  local target_commit="${2:-$COMMIT}"
  if [ "$USER_SYSTEMD_ENABLE_SERVICE" != "1" ] || ! command -v systemctl >/dev/null 2>&1; then
    return 0
  fi
  local service_uid
  service_uid="$(id -u "$SERVICE_USER")"
  "$PYTHON_BIN" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" "$metadata_release/deploy/install_managed_systemd_dropin.py" \
    --source "$metadata_release/deploy/systemd/openclaw-gateway-eimemory.conf" \
    --target "$USER_SYSTEMD_DIR/openclaw-gateway.service.d/90-eimemory-runtime.conf" \
    --root "$USER_SYSTEMD_DIR" --owner-uid "$service_uid" --render-commit "$target_commit" \
    --render-evidence-receipt-env-file "$EVIDENCE_RECEIPT_ENV_FILE"
  _run_as_service_user rm -f \
    "$USER_SYSTEMD_DIR/openclaw-gateway.service.d/40-eimemory-prompt-bridge.conf"
}

_provision_evidence_receipt_key() {
  "$PYTHON_BIN" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" "$REPO_DIR/deploy/ensure_evidence_receipt_key.py" \
    --path "$EVIDENCE_RECEIPT_ENV_FILE" \
    --user "$SERVICE_USER" \
    --group "$SERVICE_GROUP"
}

_find_prior_release_commit_for() {
  local deployed_commit="$1"
  "$PYTHON_BIN" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" "$REPO_DIR/deploy/find_prior_immutable_release.py" \
    --releases-root "$INSTALL_ROOT/releases" \
    --repo-root "$REPO_DIR" \
    --deployed-commit "$deployed_commit" \
    --runtime-root "$EIMEMORY_ROOT" \
    --scope-tenant "$EIMEMORY_DEPLOY_SCOPE_TENANT" --scope-agent "$EIMEMORY_DEPLOY_SCOPE_AGENT" \
    --scope-workspace "$EIMEMORY_DEPLOY_SCOPE_WORKSPACE" \
    --scope-user "$EIMEMORY_DEPLOY_SCOPE_USER"
}

_find_prior_release_commit() {
  _find_prior_release_commit_for "$COMMIT"
}

_select_baseline_prior_commit() {
  if [[ "${PREVIOUS_COMMIT:-}" =~ ^[0-9a-fA-F]{40}$ ]] && \
     [ "$PREVIOUS_COMMIT" != "$COMMIT" ]; then
    printf '%s\n' "$PREVIOUS_COMMIT"
    return
  fi
  _find_prior_release_commit_for "$COMMIT"
}

_pause_release_closure_reconcile() {
  if _runtime_manager_enabled; then
    # The path is included in quiesce. Never expose naked stop/reset operations.
    return 0
  fi
  if [ "$USER_SYSTEMD_ENABLE_SERVICE" != "1" ] || ! command -v systemctl >/dev/null 2>&1; then
    return 0
  fi
  _user_systemctl stop eimemory-release-closure.path eimemory-release-closure.timer eimemory-release-closure.service \
    >/dev/null 2>&1 || true
  _user_systemctl reset-failed eimemory-release-closure.service \
    eimemory-release-closure.path >/dev/null 2>&1 || true
}

_resume_release_closure_reconcile() {
  if _runtime_manager_enabled; then
    _runtime_manager_phase resume_watchers || return $?
    return 0
  fi
  if [ "$USER_SYSTEMD_ENABLE_SERVICE" != "1" ] || ! command -v systemctl >/dev/null 2>&1; then
    return 0
  fi
  _user_systemctl reset-failed eimemory-release-closure.service \
    eimemory-release-closure.path >/dev/null 2>&1 || true
  local watcher=eimemory-release-closure.path
  # Recovering an older release can restore its timer instead of a path unit.
  if ! _user_systemctl cat "$watcher" >/dev/null 2>&1; then
    watcher=eimemory-release-closure.timer
  fi
  _user_systemctl enable --now "$watcher" || return $?
  _user_systemctl is-enabled --quiet "$watcher" || return $?
  _user_systemctl is-active --quiet "$watcher"
}

_restart_current_services() {
  if _runtime_manager_enabled; then
    local managed_current
    managed_current="$(realpath -e -- "$CURRENT_LINK")" || return $?
    if [ "${managed_current##*/}" = "$COMMIT" ]; then
      _runtime_manager_phase activate || return $?
    else
      _runtime_manager_phase rollback || return $?
    fi
    _verify_release_health "$managed_current" "${managed_current##*/}" || return $?
    _runtime_manager_control single-owner >/dev/null || return $?
    return 0
  fi
  if [ "$USER_SYSTEMD_ENABLE_SERVICE" != "1" ] || ! command -v systemctl >/dev/null 2>&1; then
    return 0
  fi
  # The old release checkpoint must not race the new release's post-switch
  # closure initialization. Receipt path activation resumes afterwards.
  _pause_release_closure_reconcile || return $?
  _user_systemctl daemon-reload || return $?
  local current_release restore_failed=0
  if _user_systemctl restart eimemory-rpc.service; then
    if current_release="$(realpath -e -- "$CURRENT_LINK")"; then
      _verify_release_health "$current_release" "${current_release##*/}" || restore_failed=1
    else
      restore_failed=1
    fi
  else
    restore_failed=1
  fi
  if _openclaw_is_enabled; then
    _user_systemctl restart openclaw-gateway.service || restore_failed=1
    _wait_openclaw_gateway_ready || restore_failed=1
  fi
  # Messaging recovery must not depend on storage-side readiness: an RPC
  # health or OpenClaw readiness failure still restores the Hermes gateway,
  # so a failed deployment cannot strand the only human control channel.
  # The overall failure is still reported so fail-closed gates and later
  # steps (timers, background writers) never run on an unready core.
  _restart_hermes_gateway || restore_failed=1
  return "$restore_failed"
}

_start_managed_runtime_timers() {
  if _runtime_manager_enabled; then
    return 0
  fi
  if [ "$USER_SYSTEMD_ENABLE_SERVICE" != "1" ] || ! command -v systemctl >/dev/null 2>&1; then
    return 0
  fi
  # Enablement persists intent, but an enabled timer can remain inactive after
  # a first install or prior stop. Start managed loop timers only after the
  # current release and gateway are active so deployment cannot leave them idle.
  if _openclaw_is_enabled; then
    _user_systemctl start openclaw-loop-watch.timer || return $?
    _user_systemctl start openclaw-loop-compact.timer || return $?
  fi
  _start_learning_runtime_timers || return $?
}

_wait_openclaw_gateway_ready() {
  if ! _openclaw_is_enabled; then return 0; fi
  # Recovery can target an old release without this helper. Use the verified
  # deployment control checkout, including for rollback/recover-only.
  _run_as_service_user env HOME="$SERVICE_HOME" \
    "$PYTHON_BIN" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" "$REPO_DIR/deploy/wait_openclaw_gateway_ready.py" \
    --binary "$OPENCLAW_BIN" --config "$OPENCLAW_LOOP_CONFIG_PATH"
}

_restart_gateway_unit() {
  if _runtime_manager_enabled; then
    # Core gateways are restored during activate/rollback as one fixed phase.
    _runtime_manager_control systemctl is-active --quiet "$1"
    return $?
  fi
  # Stop-confirmed restart of one Hermes gateway unit (main or profile).
  local unit="$1" pid_file="$2" suffix="${3:-}"
  # Hermes currently reports a successful websocket close as exit status 1
  # during SIGTERM. A direct systemd restart can therefore finish the stop
  # job without starting the replacement process. Treat only that deliberate
  # stop as non-fatal only after proving that the old process has stopped.
  # A denied stop can leave the old process active; systemd start would then
  # be a no-op and its unchanged PID file must not certify a fresh process.
  local stop_exit=0 stopped_state
  if _user_systemctl stop "$unit"; then
    stop_exit=0
  else
    stop_exit=$?
  fi
  if _storage_unit_is_active "$unit"; then
    stopped_state=0
  else
    stopped_state=$?
  fi
  case "$stopped_state" in
    1) ;;
    0)
      echo "hermes_gateway_restart=failed stop_not_complete stop_exit=$stop_exit$suffix" >&2
      return 2 ;;
    *)
      echo "hermes_gateway_restart=failed stop_state_unknown stop_exit=$stop_exit$suffix" >&2
      return 2 ;;
  esac
  case "$stop_exit" in
    0|1) ;;
    *)
      echo "hermes_gateway_restart=failed stop_failed stop_exit=$stop_exit$suffix" >&2
      return 2 ;;
  esac
  _user_systemctl reset-failed "$unit" >/dev/null 2>&1 || true
  if ! _user_systemctl start "$unit"; then
    echo "hermes_gateway_restart=failed start_failed$suffix" >&2
    return 2
  fi
  local attempt main_pid gateway_pid
  for attempt in $(seq 1 60); do
    main_pid="$(_user_systemctl show "$unit" --property=MainPID --value)"
    gateway_pid=""
    if [ -r "$pid_file" ]; then
      gateway_pid="$("$PYTHON_BIN" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" -c '
import json
from pathlib import Path
import sys

text = Path(sys.argv[1]).read_text(encoding="utf-8").strip()
try:
  payload = json.loads(text)
except json.JSONDecodeError:
  value = text
else:
  value = payload.get("pid", "") if isinstance(payload, dict) else ""
value = str(value).strip()
if value.isdigit() and int(value) > 0:
  print(value)
' "$pid_file" 2>/dev/null || true)"
    fi
    local pid_matches=0
    if [ "$gateway_pid" = "$main_pid" ]; then
      pid_matches=1
    elif [ "${EIMEMORY_CONTROL_PLANE:-}" = "user" ] && \
         [[ "$main_pid" =~ ^[1-9][0-9]*$ ]] && [[ "$gateway_pid" =~ ^[1-9][0-9]*$ ]]; then
      # systemd reports a host PID; the gateway writes its private PID. Bind
      # both to the same live, owned process instead of comparing namespaces.
      if "$PYTHON_BIN" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" -c '
import os,sys,json,stat
from pathlib import Path
process=Path("/proc")/sys.argv[1]
if process.stat().st_uid!=os.geteuid():raise SystemExit(1)
fields=dict(line.split(":",1) for line in (process/"status").read_text().splitlines() if ":" in line)
pids=fields.get("NSpid", "").split()
descriptor=os.open(sys.argv[3],os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
with os.fdopen(descriptor,"rb") as stream:
    info=os.fstat(stream.fileno())
    if not stat.S_ISREG(info.st_mode) or info.st_uid!=os.geteuid() or info.st_size>65536:raise SystemExit(1)
    record=json.load(stream)
start=(process/"stat").read_text().rpartition(")")[2].split()[19]
raise SystemExit(0 if len(pids)>1 and pids[0]==sys.argv[1] and pids[-1]==sys.argv[2]
    and isinstance(record,dict) and str(record.get("pid"))==sys.argv[2]
    and str(record.get("start_time"))==start else 1)
' "$main_pid" "$gateway_pid" "$pid_file"; then pid_matches=1; fi
    fi
    if [[ "$main_pid" =~ ^[1-9][0-9]*$ ]] && [ "$pid_matches" = "1" ] && \
       _user_systemctl is-active --quiet "$unit"; then
      echo "hermes_gateway_restart=ready managed_singleton=1$suffix"
      return 0
    fi
    sleep 1
  done
  echo "hermes_gateway_restart=failed managed_singleton_not_ready$suffix" >&2
  return 2
}

_restart_hermes_gateway() {
  if _runtime_manager_enabled; then
    if _hermes_is_installed; then
      _runtime_manager_control systemctl is-active --quiet hermes-gateway.service || return $?
    fi
    return 0
  fi
  if ! _hermes_is_installed || [ "$USER_SYSTEMD_ENABLE_SERVICE" != "1" ] || \
     ! command -v systemctl >/dev/null 2>&1; then
    return 0
  fi
  if _user_systemctl cat hermes-gateway.service >/dev/null 2>&1; then
    if ! _user_systemctl daemon-reload; then
      echo "hermes_gateway_restart=failed daemon_reload_failed" >&2
      return 2
    fi
    _restart_gateway_unit hermes-gateway.service "$HERMES_HOME_DIR/gateway.pid" || return 2
    # Profile gateways (hermes-gateway-<profile>.service) load the same
    # release-bound eimemory plugin. Restart every currently active one with
    # the same stop-confirmed boundary so no colleague stays on the old
    # release. Inactive/disabled profiles are left untouched.
    local profile_unit profile_name
    for profile_unit in "${USER_SYSTEMD_DIR:-/nonexistent}"/hermes-gateway-*.service; do
      [ -f "$profile_unit" ] || continue
      profile_unit="$(basename "$profile_unit")"
      profile_name="${profile_unit#hermes-gateway-}"
      profile_name="${profile_name%.service}"
      [[ "$profile_name" =~ ^[A-Za-z0-9_.-]+$ ]] || continue
      if ! _user_systemctl is-active --quiet "$profile_unit"; then
        echo "hermes_gateway_restart=skipped_inactive unit=$profile_unit"
        continue
      fi
      _restart_gateway_unit "$profile_unit" \
        "$HERMES_HOME_DIR/profiles/$profile_name/gateway.pid" " unit=$profile_unit" || return 2
    done
  fi
}

_verify_effective_runtime_metadata() {
  local target_commit="$1"
  local target_release="${2:-$RELEASE_DIR}"
  local policy_release="${3:-$target_release}"
  if [ "$USER_SYSTEMD_ENABLE_SERVICE" != "1" ] || ! command -v systemctl >/dev/null 2>&1; then
    return 0
  fi
  local unit effective_commit discovered_output verification_output runtime_dropin_name
  local -a runtime_units=()
  local -a verification_args=(verification-units)
  local -a required_runtime_units=(
    eimemory-rpc.service
    eimemory-code-implementation-refresh.service
  )
  local -A seen_runtime_units=()
  if _openclaw_is_enabled; then
    required_runtime_units+=(openclaw-gateway.service openclaw-loop-watch.service)
  else
    verification_args+=(--exclude-openclaw)
  fi
  if ! discovered_output="$(_run_as_service_user bash -s -- "$USER_SYSTEMD_DIR" \
      < "$policy_release/deploy/discover_python_runtime_units.sh")"; then
    echo "runtime_identity=failed reason=discovery_unavailable" >&2
    return 2
  fi
  if _hermes_is_installed && _user_systemctl cat hermes-gateway.service >/dev/null 2>&1; then
    verification_args+=(--include-hermes)
  fi
  if ! verification_output="$(printf '%s\n' "$discovered_output" | \
      "$PYTHON_BIN" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" "$policy_release/deploy/runtime_identity_policy.py" \
        "${verification_args[@]}")"; then
    echo "runtime_identity=failed reason=policy_unavailable" >&2
    return 2
  fi
  if [ -z "$verification_output" ]; then
    echo "runtime_identity=failed reason=verification_units_empty" >&2
    return 2
  fi
  mapfile -t runtime_units <<< "$verification_output"
  for unit in "${runtime_units[@]}"; do
    if [[ ! "$unit" =~ ^[A-Za-z0-9_.@-]+\.service$ ]] || \
       [ -n "${seen_runtime_units[$unit]:-}" ]; then
      echo "runtime_identity=failed unit=$unit reason=verification_unit_invalid" >&2
      return 2
    fi
    seen_runtime_units["$unit"]=1
  done
  if ! runtime_dropin_name="$("$PYTHON_BIN" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" \
      "$policy_release/deploy/runtime_identity_policy.py" dropin-name)"; then
    echo "runtime_identity=failed reason=policy_unavailable" >&2
    return 2
  fi
  if [ "$runtime_dropin_name" = "zzzz-eimemory-python-runtime.conf" ]; then
    while IFS= read -r unit; do
      if _is_unselected_openclaw_unit "$unit"; then continue; fi
      if [ -n "$unit" ] && [ -z "${seen_runtime_units[$unit]:-}" ]; then
        echo "runtime_identity=failed unit=$unit reason=discovered_unit_unverified" >&2
        return 2
      fi
    done <<< "$discovered_output"
  elif [ "$runtime_dropin_name" != "90-eimemory-python-runtime.conf" ]; then
    echo "runtime_identity=failed reason=dropin_name_unauthorized" >&2
    return 2
  fi
  if _hermes_is_installed && _user_systemctl cat hermes-gateway.service >/dev/null 2>&1; then
    required_runtime_units+=(hermes-gateway.service)
  fi
  for unit in "${required_runtime_units[@]}"; do
    if [ -z "${seen_runtime_units[$unit]:-}" ]; then
      echo "runtime_identity=failed unit=$unit reason=required_unit_unverified" >&2
      return 2
    fi
  done
  for unit in "${runtime_units[@]}"; do
    case "$unit" in
      eimemory-rpc.service|openclaw-gateway.service|hermes-gateway.service)
        if ! _user_systemctl is-active --quiet "$unit"; then
          echo "runtime_identity=failed unit=$unit reason=inactive" >&2
          return 2
        fi
        ;;
      *) ;;
    esac
    if ! effective_commit="$(
      _user_systemctl show "$unit" --property=Environment --value |
        "$PYTHON_BIN" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" -c '
import shlex
import sys

name = "EIMEMORY_RUNTIME_COMMIT"
try:
    assignments = shlex.split(sys.stdin.read(), posix=True)
except ValueError:
    raise SystemExit(2)
values = [
    item.split("=", 1)[1]
    for item in assignments
    if item.partition("=")[0] == name and "=" in item
]
if len(values) != 1:
    raise SystemExit(2)
print(values[0])
'
    )"; then
      echo "runtime_identity=failed unit=$unit reason=environment_unavailable" >&2
      return 2
    fi
    if [ "$effective_commit" != "$target_commit" ]; then
      echo "runtime_identity=failed unit=$unit reason=commit_mismatch" >&2
      return 2
    fi
  done
  echo "runtime_identity=verified units=${#runtime_units[@]}"
}

_verify_hermes_integration() {
  local target_release="${1:-$RELEASE_DIR}"
  local target_commit="${2:-$COMMIT}"
  if ! _hermes_is_installed; then
    echo "hermes_closed_loop=skipped hermes_not_installed"
    return
  fi
  _run_as_service_user "$HERMES_PYTHON" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" \
    "$REPO_DIR/deploy/ensure_hermes_profile_boundary.py" \
    --hermes-agent-root "$HERMES_HOME_DIR/hermes-agent" --check || return 2
  local rpc_token rpc_url adapter_timeout hermes_runtime_env
  local -a hermes_runtime_values=()
  rpc_token="$("$PYTHON_BIN" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" -c \
    'from pathlib import Path; import sys; line=Path(sys.argv[1]).read_text(encoding="utf-8").strip(); key,sep,value=line.partition("="); sys.exit(2) if key != "EIMEMORY_RPC_AUTH_TOKEN" or not sep or not value else print(value)' \
    "$EIMEMORY_CONFIG_DIR/rpc.env")"
  if _runtime_manager_enabled; then
    hermes_runtime_env="$(_runtime_manager_control hermes-adapter-timeout)" || {
      echo "hermes_closed_loop=failed registered_runtime_environment_unavailable" >&2
      return 2
    }
  else
  hermes_runtime_env="$(_user_systemctl show hermes-gateway.service --property=MainPID --value | \
    "$PYTHON_BIN" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" -c '
import sys
from pathlib import Path


try:
    pid = int(sys.stdin.read().strip())
    if pid <= 0:
        raise ValueError("Hermes is not running")
    # EnvironmentFiles override Environment; inspect the actual process, never
    # the partial systemd declaration. Only the two validated values are output.
    assignments = Path(f"/proc/{pid}/environ").read_bytes().decode().split("\0")
except (ValueError, OSError, UnicodeError):
    raise SystemExit(2)

def unique_value(name):
    values = [
        item.split("=", 1)[1]
        for item in assignments
        if item.partition("=")[0] == name and "=" in item
    ]
    if len(values) != 1:
        raise SystemExit(2)
    return values[0]

timeout_text = unique_value("EIMEMORY_ADAPTER_TIMEOUT_SECONDS")
try:
    timeout = float(timeout_text)
except ValueError:
    raise SystemExit(2)
if not 0.1 <= timeout <= 30.0:
    raise SystemExit(2)
print(f"{timeout:g}")
')" || { echo "hermes_closed_loop=failed runtime_environment_unavailable" >&2; return 2; }
  fi
  mapfile -t hermes_runtime_values <<< "$hermes_runtime_env"
  if [ "${#hermes_runtime_values[@]}" != "1" ]; then
    echo "hermes_closed_loop=failed invalid_runtime_environment" >&2
    return 2
  fi
  rpc_url="http://127.0.0.1:8091/"
  adapter_timeout="${hermes_runtime_values[0]}"
  local -a hermes_verify_args=(
    --repo-root "$target_release" --commit "$target_commit"
    --hermes-agent-root "$HERMES_HOME_DIR/hermes-agent"
    --test-python "$REPO_DIR/.venv/bin/python"
  )
  if [ "$EIMEMORY_CODE_EVOLUTION_TRANSACTION_MODE" = "1" ]; then
    hermes_verify_args+=(--expected-implementation-digest "$EIMEMORY_CODE_EVOLUTION_PROVIDER_DIGEST")
  fi
  _run_as_service_user env \
    HOME="$SERVICE_HOME" HERMES_HOME="$HERMES_HOME_DIR" \
    PYTHONPATH="$target_release:$HERMES_HOME_DIR/hermes-agent" \
    EIMEMORY_RPC_URL="$rpc_url" EIMEMORY_RPC_TOKEN="$rpc_token" \
    EIMEMORY_ADAPTER_TIMEOUT_SECONDS="$adapter_timeout" \
    EIMEMORY_ATTESTATION_HOST_PROFILE="operator-separated-v1" \
    EIMEMORY_HERMES_ATTESTATION_TOKEN_FILE="$HERMES_ATTESTATION_TOKEN_FILE" \
    EIMEMORY_ADAPTER_RECEIPT_HANDOFF_FILE="$HERMES_RECEIPT_HANDOFF_FILE" \
    EIMEMORY_RUNTIME_COMMIT="$target_commit" \
    EIMEMORY_TENANT_ID="$EIMEMORY_DEPLOY_SCOPE_TENANT" \
    EIMEMORY_AGENT_ID="$EIMEMORY_DEPLOY_SCOPE_AGENT" \
    EIMEMORY_WORKSPACE_ID="$EIMEMORY_DEPLOY_SCOPE_WORKSPACE" \
    EIMEMORY_USER_ID="$EIMEMORY_DEPLOY_SCOPE_USER" \
    "$HERMES_PYTHON" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" "$target_release/deploy/verify_hermes_integration.py" \
      "${hermes_verify_args[@]}"
  unset rpc_token rpc_url adapter_timeout hermes_runtime_env
}

_install_candidate_runtime_metadata() {
  if _runtime_manager_enabled; then
    _refresh_openclaw_gateway_metadata "$RELEASE_DIR" "$COMMIT" || return $?
    _install_current_runtime_metadata "$RELEASE_DIR" "$COMMIT" "$REPO_DIR" || return $?
    _install_openclaw_loop_compat_script "$RELEASE_DIR" || return $?
    _refresh_openclaw_plugin_registry || return $?
    return 0
  fi
  if [ "$USER_SYSTEMD_ENABLE_SERVICE" = "1" ] && command -v systemctl >/dev/null 2>&1; then
    _run_as_service_user mkdir -p "$USER_SYSTEMD_DIR"
    # Migrate away from polling. The dedicated receipt signal changes only
    # after a real platform acceptance, so path activation cannot be driven by
    # unrelated high-frequency reply-ledger updates.
    _user_systemctl disable --now eimemory-release-closure.timer >/dev/null 2>&1 || true
    _run_as_service_user rm -f "$USER_SYSTEMD_DIR/eimemory-release-closure.timer"
    _user_systemctl daemon-reload
    if _openclaw_is_enabled; then
    _install_as_service_user 0644 \
      "$RELEASE_DIR/deploy/systemd/openclaw-loop-watch.service" "$USER_SYSTEMD_DIR/openclaw-loop-watch.service"
    _install_as_service_user 0644 \
      "$RELEASE_DIR/deploy/systemd/openclaw-loop-watch.timer" "$USER_SYSTEMD_DIR/openclaw-loop-watch.timer"
    _install_as_service_user 0644 \
      "$RELEASE_DIR/deploy/systemd/openclaw-loop-compact.service" "$USER_SYSTEMD_DIR/openclaw-loop-compact.service"
    _install_as_service_user 0644 \
      "$RELEASE_DIR/deploy/systemd/openclaw-loop-compact.timer" "$USER_SYSTEMD_DIR/openclaw-loop-compact.timer"
    fi
    _install_as_service_user 0644 \
      "$RELEASE_DIR/deploy/systemd/eimemory-release-closure.service" "$USER_SYSTEMD_DIR/eimemory-release-closure.service"
    _install_as_service_user 0644 \
      "$RELEASE_DIR/deploy/systemd/eimemory-release-closure.path" "$USER_SYSTEMD_DIR/eimemory-release-closure.path"
    _refresh_openclaw_gateway_metadata "$RELEASE_DIR" "$COMMIT"
    _install_current_runtime_metadata "$RELEASE_DIR" "$COMMIT" "$REPO_DIR"
    _user_systemctl daemon-reload
    _user_systemctl enable eimemory-rpc.service
    if _openclaw_is_enabled; then
      _user_systemctl enable openclaw-loop-watch.timer
      _user_systemctl enable openclaw-loop-compact.timer
    fi
    _user_systemctl enable eimemory-release-closure.path
  fi
  _install_openclaw_loop_compat_script "$RELEASE_DIR"
  _refresh_openclaw_plugin_registry
}

_verify_release_health() {
  local target_release="$1"
  local target_commit="$2"
  if [ "$USER_SYSTEMD_ENABLE_SERVICE" != "1" ]; then
    return 0
  fi
  local target_version
  target_version="$(_release_version "$target_release")"
  local verifier="$target_release/deploy/verify_release_health.py"
  if [ ! -f "$verifier" ]; then
    verifier="$REPO_DIR/deploy/verify_release_health.py"
  fi
  local attempt
  for attempt in 1 2 3 4 5 6 7 8 9 10; do
    if "$target_release/.venv/bin/python" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" \
      "$verifier" \
      --url "$EIMEMORY_HEALTH_URL" --commit "$target_commit" \
      --version "$target_version" --release-dir "$target_release"; then
      return 0
    fi
    sleep 1
  done
  return 2
}

_prepare_release_receipt_source() {
  # Plugin discovery can import through the current symlink after staging.
  # Normalize generated bytecode at the receipt boundary, never ignore it in
  # the verifier. The full Git tree must still match, including integrations.
  "$PYTHON_BIN" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" "$REPO_DIR/deploy/clean_release_bytecode.py" \
    --release-dir "$RELEASE_DIR" --releases-root "$INSTALL_ROOT/releases" || return $?
  "$PYTHON_BIN" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" "$REPO_DIR/deploy/clean_release_bytecode.py" \
    --validate-source --release-dir "$RELEASE_DIR" \
    --releases-root "$INSTALL_ROOT/releases" --repo-root "$REPO_DIR" \
    --commit "$COMMIT" || return $?
}

_verify_current_deployment_receipt() {
  local receipt_id="$1"
  # Re-read in a separate process after the receipt writer has committed, using
  # the same native authority reader as watch/nightly. Never trust an exit-zero
  # recorder or a remembered receipt id as proof that the authority is visible.
  env EIMEMORY_ROOT="$EIMEMORY_ROOT" EIMEMORY_CONFIG_DIR="$EIMEMORY_CONFIG_DIR" \
    EIMEMORY_EVIDENCE_RECEIPT_ENV_FILE="$EVIDENCE_RECEIPT_ENV_FILE" \
    EIMEMORY_RUNTIME_COMMIT="$COMMIT" \
    "$RELEASE_DIR/.venv/bin/python" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" - "$COMMIT" "$receipt_id" \
      "$EIMEMORY_DEPLOY_SCOPE_AGENT" "$EIMEMORY_DEPLOY_SCOPE_WORKSPACE" \
      "$EIMEMORY_DEPLOY_SCOPE_USER" "$EIMEMORY_DEPLOY_SCOPE_TENANT" <<'PY'
import json
import sys
from types import SimpleNamespace

from eimemory.config.loader import load_settings
from eimemory.governance.release.evidence_contract import current_deployment_receipt_for_owner
from eimemory.models.records import ScopeRef
from eimemory.storage.runtime_store import RuntimeStore
from eimemory.version import __version__

commit, receipt_id, agent, workspace, user, tenant = sys.argv[1:]
settings = load_settings()
store = RuntimeStore(settings.root)
try:
    identity = current_deployment_receipt_for_owner(SimpleNamespace(store=store), receipt_id, ScopeRef.from_dict({
        'tenant_id': tenant, 'agent_id': agent, 'workspace_id': workspace, 'user_id': user,
    }), expected_commit=commit, expected_version=__version__)
    if (identity is None or identity.commit != commit or identity.version != __version__
            or identity.receipt_id != receipt_id):
        raise SystemExit('current_deployment_receipt_unavailable')
    print(json.dumps({'current_deployment_receipt_verified': True,
                      'commit': identity.commit, 'receipt_id': identity.receipt_id}))
finally:
    store.close()
PY
}

_managed_validation_gate() {
  [ -n "${EIMEMORY_RUNTIME_TRANSITION_JOB:-}" ] || return 2
  # Transport only: the controller schedules a separate PID1 child whose
  # entire target/controller source is read-only. No gate is evaluated here.
  _run_as_service_user "$PYTHON_BIN" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" \
    "$REPO_DIR/deploy/run_code_deployment_gate.py" \
    --job-key "$EIMEMORY_RUNTIME_TRANSITION_JOB" --operation "$1"
}

_record_deployment_receipt() {
  if [ "$USER_SYSTEMD_ENABLE_SERVICE" != "1" ]; then
    return 0
  fi
  _prepare_release_receipt_source || return $?
  if [ -n "${EIMEMORY_RUNTIME_TRANSITION_JOB:-}" ]; then
    _managed_validation_gate receipt
    return $?
  fi
  local trusted_prior="${BASELINE_PRIOR_COMMIT:-${PREVIOUS_COMMIT:-}}"
  local args=(
    --repo-root "$REPO_DIR" --current-link "$CURRENT_LINK"
    --health-url "$EIMEMORY_HEALTH_URL" --prior-commit "$trusted_prior"
    --deployed-commit "$COMMIT"
    --scope-tenant "$EIMEMORY_DEPLOY_SCOPE_TENANT" --scope-agent "$EIMEMORY_DEPLOY_SCOPE_AGENT"
    --scope-workspace "$EIMEMORY_DEPLOY_SCOPE_WORKSPACE"
    --scope-user "$EIMEMORY_DEPLOY_SCOPE_USER" --json
  )
  if [ "$EIMEMORY_CODE_EVOLUTION_TRANSACTION_MODE" = "1" ]; then
    args+=(
      --strict-transaction
      --transaction-id "$EIMEMORY_CODE_EVOLUTION_TRANSACTION_ID"
      --authorization-digest "$EIMEMORY_CODE_EVOLUTION_AUTHORIZATION_DIGEST"
      --policy-digest "$EIMEMORY_CODE_EVOLUTION_POLICY_DIGEST"
      --patch-digest "$EIMEMORY_CODE_EVOLUTION_PATCH_DIGEST"
      --candidate-tree-digest "$EIMEMORY_CODE_EVOLUTION_CANDIDATE_TREE_DIGEST"
      --observation-deadline "$EIMEMORY_CODE_EVOLUTION_OBSERVATION_DEADLINE"
      --provider-implementation-digest "$EIMEMORY_CODE_EVOLUTION_PROVIDER_DIGEST"
      --code-evolution-lineage-json "$EIMEMORY_CODE_EVOLUTION_LINEAGE_JSON"
    )
    local receipt_digest
    IFS=',' read -r -a receipt_digests <<< "$EIMEMORY_CODE_EVOLUTION_VERIFICATION_RECEIPTS"
    for receipt_digest in "${receipt_digests[@]}"; do
      [ -n "$receipt_digest" ] && args+=(--verification-receipt-digest "$receipt_digest")
    done
  fi
  # The RPC may still be warming up right after the core-service restart
  # (health ready/identity fields not yet populated). Retry only those
  # transient health verdicts, bounded; every identity check stays intact and
  # any other verdict is returned immediately.
  local attempt receipt_output receipt_rc
  for attempt in $(seq 1 "${EIMEMORY_RECEIPT_HEALTH_RETRIES:-6}"); do
    receipt_rc=0
    receipt_output="$(env EIMEMORY_ROOT="$EIMEMORY_ROOT" EIMEMORY_CONFIG_DIR="$EIMEMORY_CONFIG_DIR" \
      EIMEMORY_EVIDENCE_RECEIPT_ENV_FILE="$EVIDENCE_RECEIPT_ENV_FILE" \
      EIMEMORY_RUNTIME_COMMIT="$COMMIT" \
      "$RELEASE_DIR/.venv/bin/python" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" "$REPO_DIR/deploy/record_deployment_receipt.py" \
        "${args[@]}")" || receipt_rc=$?
    printf '%s\n' "$receipt_output"
    if [ "$receipt_rc" -eq 0 ]; then
      local receipt_id
      receipt_id="$(printf '%s' "$receipt_output" | /usr/bin/env python3 -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" -c 'import json,re,sys
try:
    d=json.loads(sys.stdin.read())
except Exception:
    d={}
rid=d.get("promotion_request_id") if isinstance(d,dict) else None
if (not isinstance(d,dict) or d.get("ok") is not True
        or d.get("report_type") != "deployment_receipt" or d.get("commit") != sys.argv[1]
        or not isinstance(rid,str) or re.fullmatch(r"rec_[A-Za-z0-9_-]+",rid) is None):
    raise SystemExit(1)
print(rid)' "$COMMIT" 2>/dev/null)" || {
        echo "deployment_receipt=failed recorder_contract_invalid" >&2
        return 2
      }
      _verify_current_deployment_receipt "$receipt_id" || return $?
      echo "deployment_receipt_id=$receipt_id commit=$COMMIT"
      return 0
    fi
    case "$receipt_output" in
      *'"health_identity_missing"'*|*'"health_fetch_failed"'*) ;;
      *) return "$receipt_rc" ;;
    esac
    echo "deployment_receipt_retry=transient_health attempt=$attempt" >&2
    sleep "${EIMEMORY_RECEIPT_HEALTH_RETRY_SECONDS:-10}"
  done
  return "$receipt_rc"
}

_record_release_lineage() {
  if [ "$USER_SYSTEMD_ENABLE_SERVICE" != "1" ]; then
    return 0
  fi
  if [ -n "${EIMEMORY_RUNTIME_TRANSITION_JOB:-}" ]; then
    # The same native lineage writer runs inside pre_observation/post_resume,
    # alongside its actual gate evidence. Do not run target Python on RW code.
    echo "release_lineage=bound_to_managed_gate"
    return 0
  fi
  env EIMEMORY_ROOT="$EIMEMORY_ROOT" EIMEMORY_CONFIG_DIR="$EIMEMORY_CONFIG_DIR" \
    EIMEMORY_EVIDENCE_RECEIPT_ENV_FILE="$EVIDENCE_RECEIPT_ENV_FILE" \
    EIMEMORY_RUNTIME_COMMIT="$COMMIT" \
    "$RELEASE_DIR/.venv/bin/python" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" \
      "$RELEASE_DIR/deploy/record_release_lineage.py" \
      --repo-root "$REPO_DIR" --current-commit "$COMMIT" \
      --scope-tenant "$EIMEMORY_DEPLOY_SCOPE_TENANT" --scope-agent "$EIMEMORY_DEPLOY_SCOPE_AGENT" \
      --scope-workspace "$EIMEMORY_DEPLOY_SCOPE_WORKSPACE" \
      --scope-user "$EIMEMORY_DEPLOY_SCOPE_USER"
}

_capture_prior_health_snapshot() {
  if [ "$EIMEMORY_POST_SWITCH_GATES" != "1" ] || [ "$USER_SYSTEMD_ENABLE_SERVICE" != "1" ]; then
    return 0
  fi
  if [[ ! "${COMMIT:-}" =~ ^[0-9a-fA-F]{40}$ ]]; then
    echo "prior_health_capture=failed invalid_candidate_commit" >&2
    return 2
  fi
  local snapshot_file
  if ! snapshot_file="$(mktemp "$INSTALL_ROOT/.prior-health-${COMMIT}-XXXXXXXX.json")"; then
    echo "prior_health_capture=failed" >&2
    return 2
  fi
  PRIOR_HEALTH_SNAPSHOT_FILE="$snapshot_file"
  if ! chmod 0600 "$snapshot_file"; then
    rm -f -- "$PRIOR_HEALTH_SNAPSHOT_FILE"
    PRIOR_HEALTH_SNAPSHOT_FILE=""
    echo "prior_health_capture=failed" >&2
    return 2
  fi
  if ! "$RELEASE_DIR/.venv/bin/python" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" \
      "$RELEASE_DIR/deploy/capture_prior_health_snapshot.py" \
      --health-url "$EIMEMORY_HEALTH_URL" >"$snapshot_file"; then
    rm -f -- "$PRIOR_HEALTH_SNAPSHOT_FILE"
    PRIOR_HEALTH_SNAPSHOT_FILE=""
    echo "prior_health_capture=failed" >&2
    return 2
  fi
  if [ "$(id -u)" -eq 0 ]; then
    if ! chown "$SERVICE_USER:$SERVICE_GROUP" "$snapshot_file"; then
      rm -f -- "$PRIOR_HEALTH_SNAPSHOT_FILE"
      PRIOR_HEALTH_SNAPSHOT_FILE=""
      echo "prior_health_capture=failed" >&2
      return 2
    fi
  fi
}

_preflight_research_review_configuration() {
  if [ "$USER_SYSTEMD_ENABLE_SERVICE" != "1" ]; then
    return 0
  fi
  # Check durable service configuration, never the controller's transient env.
  # This validates configuration only; it does not call or certify a provider.
  _run_as_service_user "$RELEASE_DIR/.venv/bin/python" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" \
    "$RELEASE_DIR/deploy/run_with_governance_env.py" \
    --env-file "$GOVERNANCE_ENV_FILE" --optional --check-research-review
}

_run_pre_switch_production_recall_bootstrap() {
  if [ "$EIMEMORY_POST_SWITCH_GATES" != "1" ] || [ "$USER_SYSTEMD_ENABLE_SERVICE" != "1" ]; then
    return 0
  fi
  local trusted_prior="${BASELINE_PRIOR_COMMIT:-${PREVIOUS_COMMIT:-}}"
  if [[ ! "$trusted_prior" =~ ^[0-9a-fA-F]{40}$ ]]; then
    echo "Production recall bootstrap requires the verified prior commit" >&2
    return 2
  fi
  if [ -z "${PRIOR_HEALTH_SNAPSHOT_FILE:-}" ] || \
     [ ! -f "$PRIOR_HEALTH_SNAPSHOT_FILE" ] || \
     [ -L "$PRIOR_HEALTH_SNAPSHOT_FILE" ]; then
    echo "Production recall bootstrap requires a protected prior health snapshot" >&2
    return 2
  fi
  local bootstrap_status=0
  if _run_as_service_user env \
    EIMEMORY_ROOT="$EIMEMORY_ROOT" \
    EIMEMORY_CONFIG_DIR="$EIMEMORY_CONFIG_DIR" \
    EIMEMORY_RUNTIME_COMMIT="$COMMIT" \
    "$PYTHON_BIN" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" "$RELEASE_DIR/deploy/run_with_governance_env.py" \
      --env-file "$GOVERNANCE_ENV_FILE" --optional \
      --runtime-recall-config-dir "$EIMEMORY_CONFIG_DIR" \
      --runtime-recall-root "$EIMEMORY_ROOT" \
      --optional-runtime-authority-env-file "$EIMEMORY_CONFIG_DIR/runtime-authority.env" -- \
      "$RELEASE_DIR/.venv/bin/python" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" \
        "$RELEASE_DIR/deploy/bootstrap_production_recall.py" \
        --candidate-commit "$COMMIT" --prior-commit "$trusted_prior" \
        --current-link "$CURRENT_LINK" --health-url "$EIMEMORY_HEALTH_URL" \
        --prior-health-snapshot "$PRIOR_HEALTH_SNAPSHOT_FILE" \
        --root "$EIMEMORY_ROOT" \
        --tenant "$EIMEMORY_DEPLOY_SCOPE_TENANT" --agent "$EIMEMORY_DEPLOY_SCOPE_AGENT" \
        --workspace "$EIMEMORY_DEPLOY_SCOPE_WORKSPACE" \
        --user "$EIMEMORY_DEPLOY_SCOPE_USER"; then
    bootstrap_status=0
  else
    bootstrap_status=$?
  fi
  rm -f -- "$PRIOR_HEALTH_SNAPSHOT_FILE"
  PRIOR_HEALTH_SNAPSHOT_FILE=""
  return "$bootstrap_status"
}

_observe_pre_switch_l5() {
  if [ "${EIMEMORY_POST_SWITCH_GATES:-0}" != "1" ] || \
     [ "${USER_SYSTEMD_ENABLE_SERVICE:-0}" != "1" ]; then
    return 0
  fi
  # A maintenance operator may stop a known failing optional evidence write.
  # Keep predecessor capture enabled by default and mandatory for autonomous
  # transactions; storage migration and post-switch validation are separate.
  if [ "${EIMEMORY_PRE_SWITCH_L5_BOOTSTRAP:-1}" = "0" ] && \
     [ "${EIMEMORY_CODE_EVOLUTION_TRANSACTION_MODE:-0}" = "0" ]; then
    echo "l5_pre_switch_bootstrap=skipped reason=explicit_maintenance_opt_out"
    return 0
  fi
  local trusted_prior="${BASELINE_PRIOR_COMMIT:-${PREVIOUS_COMMIT:-}}"
  if ! _capture_prior_health_snapshot; then
    echo "l5_pre_switch_bootstrap=error stage=prior_health_capture" >&2
    return 0
  fi
  if [[ ! "$trusted_prior" =~ ^[0-9a-fA-F]{40}$ ]]; then
    rm -f -- "${PRIOR_HEALTH_SNAPSHOT_FILE:-}"
    PRIOR_HEALTH_SNAPSHOT_FILE=""
    echo "l5_pre_switch_bootstrap=degraded reason=prior_commit_unavailable" >&2
    return 0
  fi
  BASELINE_PRIOR_COMMIT="$trusted_prior"
  local bootstrap_status=0
  if _run_pre_switch_production_recall_bootstrap; then
    bootstrap_status=0
  else
    bootstrap_status=$?
  fi
  case "$bootstrap_status" in
    0) echo "l5_pre_switch_bootstrap=ready" ;;
    1) echo "l5_pre_switch_bootstrap=degraded exit_status=1" >&2 ;;
    *) echo "l5_pre_switch_bootstrap=error exit_status=$bootstrap_status" >&2 ;;
  esac
  return 0
}

_release_closure_requested() {
  case "${EIMEMORY_RELEASE_CLOSURE_MODE:-auto}" in
    always) return 0 ;;
    never) return 1 ;;
  esac
  if [ "${EIMEMORY_CODE_EVOLUTION_TRANSACTION_MODE:-0}" = "1" ]; then
    return 0
  fi
  local trusted_prior="${BASELINE_PRIOR_COMMIT:-${PREVIOUS_COMMIT:-}}"
  if [[ ! "$trusted_prior" =~ ^[0-9a-fA-F]{40}$ ]] || \
     [[ ! "${COMMIT:-}" =~ ^[0-9a-fA-F]{40}$ ]]; then
    return 0
  fi
  local impact_status
  if RELEASE_IMPACT_JSON="$(
    "$PYTHON_BIN" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" "$RELEASE_DIR/deploy/release_impact.py" \
      --repository "$REPO_DIR" --prior-commit "$trusted_prior" \
      --current-commit "$COMMIT"
  )"; then
    return 0
  else
    impact_status=$?
  fi
  if [ "$impact_status" = "1" ]; then
    return 1
  fi
  echo "warning: release impact classification failed; requiring closure" >&2
  RELEASE_IMPACT_JSON=""
  return 0
}

_run_post_switch_closure() {
  if [ "$EIMEMORY_POST_SWITCH_GATES" != "1" ] || [ "$USER_SYSTEMD_ENABLE_SERVICE" != "1" ]; then
    BUSINESS_CLOSURE_OUTCOME="skipped"
    return 0
  fi
  if ! _release_closure_requested; then
    BUSINESS_CLOSURE_OUTCOME="skipped"
    if [ "$EIMEMORY_RELEASE_CLOSURE_MODE" = "never" ]; then
      echo "release_closure=skipped mode=never reason=explicit_mode"
    else
      echo "release_closure=skipped mode=$EIMEMORY_RELEASE_CLOSURE_MODE reason=lightweight_release"
    fi
    return 0
  fi
  if [ -n "$RELEASE_IMPACT_JSON" ]; then
    echo "release_impact=$RELEASE_IMPACT_JSON"
  fi
  local closure_output closure_status summary_status summary_json closure_outcome
  local trusted_prior="${BASELINE_PRIOR_COMMIT:-${PREVIOUS_COMMIT:-}}"
  closure_output="$(mktemp "$INSTALL_ROOT/.release-closure-${COMMIT}-XXXXXXXX.json")"
  chmod 0600 "$closure_output"
  if [ "$(id -u)" -eq 0 ]; then
    chown "$SERVICE_USER:$SERVICE_GROUP" "$closure_output"
  fi
  if _run_as_service_user env EIMEMORY_ROOT="$EIMEMORY_ROOT" EIMEMORY_CONFIG_DIR="$EIMEMORY_CONFIG_DIR" \
    EIMEMORY_EVIDENCE_RECEIPT_ENV_FILE="$EVIDENCE_RECEIPT_ENV_FILE" \
    EIMEMORY_RUNTIME_COMMIT="$COMMIT" \
    "$PYTHON_BIN" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" "$RELEASE_DIR/deploy/run_with_governance_env.py" \
      --env-file "$GOVERNANCE_ENV_FILE" --optional \
      --runtime-recall-config-dir "$EIMEMORY_CONFIG_DIR" \
      --runtime-recall-root "$EIMEMORY_ROOT" \
      --optional-runtime-authority-env-file "$EIMEMORY_CONFIG_DIR/runtime-authority.env" -- \
      "$RELEASE_DIR/.venv/bin/eimemory" learn release-closure \
        --repo-root "$REPO_DIR" --current-link "$CURRENT_LINK" \
        --health-url "$EIMEMORY_HEALTH_URL" --prior-commit "$trusted_prior" \
        --scope-tenant "$EIMEMORY_DEPLOY_SCOPE_TENANT" --scope-agent "$EIMEMORY_DEPLOY_SCOPE_AGENT" \
        --scope-workspace "$EIMEMORY_DEPLOY_SCOPE_WORKSPACE" \
        --scope-user "$EIMEMORY_DEPLOY_SCOPE_USER" --json \
        >"$closure_output"; then
    closure_status=0
  else
    closure_status=$?
  fi
  # One processor reads the original bytes once, preserves them, computes
  # the summary and registers the incident from that same snapshot.
  if summary_json="$(
    _run_as_service_user env EIMEMORY_ROOT="$EIMEMORY_ROOT" EIMEMORY_CONFIG_DIR="$EIMEMORY_CONFIG_DIR" \
      "$RELEASE_DIR/.venv/bin/python" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" "$RELEASE_DIR/deploy/record_release_closure_incident.py" \
      --path "$closure_output" --enforce-gate \
      --evidence-dir "$EIMEMORY_LOG_DIR/release-closure-captures" \
      --expected-commit "$COMMIT" --attempt-id "$STORAGE_ATTEMPT_ID" \
      --closure-exit-status "$closure_status" \
      --scope-tenant "$EIMEMORY_DEPLOY_SCOPE_TENANT" --scope-agent "$EIMEMORY_DEPLOY_SCOPE_AGENT" \
      --scope-workspace "$EIMEMORY_DEPLOY_SCOPE_WORKSPACE" \
      --scope-user "$EIMEMORY_DEPLOY_SCOPE_USER"
  )"; then
    summary_status=0
  else
    summary_status=$?
  fi
  if [ -n "$summary_json" ]; then
    printf '%s\n' "$summary_json"
  fi
  local closure_block
  closure_block="$(
    printf '%s' "$summary_json" | "$PYTHON_BIN" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" -c \
      'import json,re,sys
data=json.load(sys.stdin)
safe=lambda v: v if isinstance(v,str) and re.fullmatch(r"[A-Za-z0-9_.:-]{1,120}",v) else "unknown"
print(safe(data.get("blocked_stage")), safe(data.get("blocked_reason")))' 2>/dev/null
  )" || closure_block="unknown unknown"
  CLOSURE_BLOCKED_STAGE="${closure_block%% *}"
  CLOSURE_BLOCKED_REASON="${closure_block#* }"
  if closure_outcome="$(
    printf '%s' "$summary_json" | "$PYTHON_BIN" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" -c \
      'import json,sys; value=json.load(sys.stdin).get("business_closure_outcome"); allowed={"closure_complete","data_accumulating","ready_for_observation","failed"}; sys.exit(2) if value not in allowed else print(value)'
  )"; then
    :
  else
    closure_outcome="failed"
    summary_status=2
  fi
  # The processor binds the original process status into its verdict.
  # Only a fully validated channel wait may admit the producer's exit 1;
  # crashes, malformed output and claimed-success/nonzero contradictions fail.
  if [ "$summary_status" = "0" ]; then
    BUSINESS_CLOSURE_OUTCOME="$closure_outcome"
  else
    BUSINESS_CLOSURE_OUTCOME="failed"
  fi
  # Delete the temporary input only after the exact bytes were archived.
  # A processor/DB failure is not reclassified as evidence_waiting.
  if printf '%s' "$summary_json" | "$PYTHON_BIN" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" -c \
      'import json,sys; sys.exit(0 if json.load(sys.stdin).get("capture_saved") is True else 1)'; then
    rm -f "$closure_output"
  else
    echo "release_closure_input_preserved=$closure_output" >&2
    summary_status=2
  fi
  if [ "$summary_status" != "0" ] && [ -n "$summary_json" ]; then
    local ordinary_admission
    ordinary_admission="$(
      printf '%s' "$summary_json" | "$PYTHON_BIN" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" -c \
        'import json,sys
data=json.load(sys.stdin)
print("admitted" if data.get("ordinary_release_admission")=="admitted" and data.get("recording_ok") is True and data.get("blocked_reason") in {"bootstrap_pending_non_recall_l5_evidence_incomplete","readiness_not_l5","bootstrap_data_pending_readiness_invalid"} and not (data.get("failure_signals") or {}).get("hard_errors") and (data.get("execution") or {}).get("closure_exit_status") in (0,1) and data.get("l5_certification")!="certified" else "denied")' 2>/dev/null
    )" || ordinary_admission="denied"
    if [ "$ordinary_admission" = "admitted" ]; then
      echo "ordinary_release_admission=admitted l5_certification=incomplete production_quality=uncertified"
      echo "ordinary_release_note=quality_or_l5_gap_does_not_deny_ordinary_release"
      BUSINESS_CLOSURE_OUTCOME="$closure_outcome"
      return 0
    fi
  fi
  return "$summary_status"
}

_release_closure_retry_state() {
  # queued: a valid waiting checkpoint for exactly this commit exists.
  # not_queued: none exists (or it belongs to another commit).
  # invalid/unknown: unreadable checkpoint or checker failure.
  local pending="${EIMEMORY_RELEASE_CLOSURE_PENDING_PATH:-$EIMEMORY_ROOT/state/release-closure-pending.json}"
  "$PYTHON_BIN" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" -c \
    'import json,sys
path,commit=sys.argv[1],sys.argv[2].strip().lower()
try:
    with open(path,encoding="utf-8") as handle:
        data=json.load(handle)
except FileNotFoundError:
    print("not_queued"); raise SystemExit(0)
except (OSError,ValueError):
    print("invalid"); raise SystemExit(0)
queued=(isinstance(data,dict)
        and data.get("schema_version")=="release_closure_pending.v1"
        and data.get("status")=="waiting_for_channel_acceptance"
        and str(data.get("current_commit") or "").strip().lower()==commit)
print("queued" if queued else "not_queued")' "$pending" "${COMMIT:-}" 2>/dev/null || echo "unknown"
}

_run_post_deploy_validation() {
  if [ "$EIMEMORY_POST_SWITCH_GATES" != "1" ] || [ "$USER_SYSTEMD_ENABLE_SERVICE" != "1" ]; then
    BUSINESS_CLOSURE_OUTCOME="skipped"
    echo "post_deploy_validation=skipped"
    { [ "$EIMEMORY_CODE_EVOLUTION_TRANSACTION_MODE" = "1" ] || [ -n "${EIMEMORY_RUNTIME_TRANSITION_JOB:-}" ]; } && return 2
    # The failed transaction-mode predicate above is the most recent status;
    # make the legacy/non-strict skip explicitly successful under `set -e`.
    return 0
  fi
  if [ -n "${EIMEMORY_RUNTIME_TRANSITION_JOB:-}" ]; then
    if [ "$EIMEMORY_CODE_EVOLUTION_TRANSACTION_MODE" = "1" ]; then
      _managed_validation_gate pre_observation || return $?
      BUSINESS_CLOSURE_OUTCOME="ready_for_observation"
    else
      # The worker still has to refresh receipt bindings, clean bytecode and
      # validate settings. Its independent native child seals those facts
      # before the controller may complete this manual release.
      BUSINESS_CLOSURE_OUTCOME="deferred_to_worker"
    fi
    echo "post_deploy_validation=process_succeeded business_closure_outcome=$BUSINESS_CLOSURE_OUTCOME"
    return 0
  fi
  local degraded=0
  if ! _record_deployment_receipt || ! _maybe_fail_stage receipt; then
    echo "warning: post-deploy deployment receipt is pending retry" >&2
    degraded=1
  fi
  if ! _record_release_lineage || ! _maybe_fail_stage lineage; then
    echo "warning: post-deploy release lineage is pending retry" >&2
    degraded=1
  fi
  if ! _run_post_switch_closure || ! _maybe_fail_stage acceptance; then
    # Only a durable checkpoint for this commit is a queued retry (consumed by
    # eimemory-release-closure.path/.service). Any other blocked closure has
    # no automatic retry; do not claim one.
    local closure_retry
    closure_retry="$(_release_closure_retry_state)"
    echo "release_closure_retry=$closure_retry"
    if [ "$closure_retry" = "queued" ]; then
      echo "warning: post-deploy business closure is pending retry" >&2
    else
      echo "warning: post-deploy business closure did not complete; no automatic retry is queued (blocked_stage=${CLOSURE_BLOCKED_STAGE:-unknown} blocked_reason=${CLOSURE_BLOCKED_REASON:-unknown}); rerun release closure once the reported evidence exists" >&2
    fi
    degraded=1
  fi
  if [ "$degraded" = "1" ]; then
    echo "post_deploy_validation=degraded"
  else
    echo "post_deploy_validation=process_succeeded business_closure_outcome=$BUSINESS_CLOSURE_OUTCOME"
  fi
  if [ "$EIMEMORY_CODE_EVOLUTION_TRANSACTION_MODE" = "1" ] && [ "$degraded" = "1" ]; then
    return 2
  fi
}

_rollback_current_release() {
  local rollback_failed=0
  local link_restored=1
  local rollback_mode="${1:-restore}"
  # A successful rename is visible even if its following fsync (or the shell
  # assignment) failed. Reconcile the live link with the journal-bound target.
  if [ "$(realpath -e -- "$CURRENT_LINK" 2>/dev/null)" = "$RELEASE_DIR" ]; then
    CURRENT_SWITCHED=1
  fi
  case "$rollback_mode" in
    restore) ;;
    resume_validation)
      # The validated journal classifier, not an environment switch, selects
      # this path. Never replay an old snapshot over new prior-release writes.
      if [ "$STORAGE_TRANSACTION_ACTIVE" != "1" ] || \
         [ "$(realpath -e -- "$CURRENT_LINK")" != "$PREVIOUS_CURRENT" ] || \
         [ -e "$EIMEMORY_ROOT/state/.storage-restore-journal.json" ] || \
         [ -L "$EIMEMORY_ROOT/state/.storage-restore-journal.json" ]; then
        echo "rollback_resume=failed restore_not_durably_complete" >&2
        return 1
      fi
      case "${STORAGE_TRANSACTION_PHASE:-}" in
        rollback_storage_restored|rollback_metadata_ready|rollback_validating) ;;
        *) echo "rollback_resume=failed invalid_phase" >&2; return 1 ;;
      esac
      STORAGE_RESTORED=1
      echo "rollback_resume=validation_only preserve_current_prior_data=1"
      ;;
    *) echo "rollback_resume=failed invalid_mode" >&2; return 1 ;;
  esac
  if ! rm -f "$CURRENT_LINK.next" 2>/dev/null; then
    echo "rollback_step=cleanup_next status=failed" >&2
    rollback_failed=1
  fi
  if [ "$STORAGE_TRANSACTION_ACTIVE" != "1" ] && \
     [ "$USER_SYSTEMD_ENABLE_SERVICE" = "1" ] && command -v systemctl >/dev/null 2>&1; then
    if ! _capture_storage_writers; then
      echo "rollback_step=capture_writers status=failed" >&2
      return 1
    fi
    if ! _begin_storage_release_transaction; then
      echo "rollback_step=begin_transaction status=failed" >&2
      return 1
    fi
  fi
  if [ "$STORAGE_TRANSACTION_ACTIVE" = "1" ] && [ "$rollback_mode" = "restore" ]; then
    if [ "$STORAGE_SNAPSHOT_READY" = "1" ]; then
      if ! _update_storage_release_transaction rollback_started 1 "$STORAGE_VACUUM_BACKUP"; then
        echo "rollback_step=mark_started status=failed" >&2
        return 1
      fi
    else
      if ! _update_storage_release_transaction rollback_started 0; then
        echo "rollback_step=mark_started status=failed" >&2
        return 1
      fi
    fi
  fi
  if [ "$STORAGE_SNAPSHOT_READY" = "1" ] || \
     { [ "$USER_SYSTEMD_ENABLE_SERVICE" = "1" ] && command -v systemctl >/dev/null 2>&1; }; then
    if ! _stop_storage_writers; then
      echo "rollback_step=stop_writers status=failed" >&2
      return 1
    fi
  fi
  if [ "$CURRENT_SWITCHED" = "1" ] && [ "$rollback_mode" = "restore" ]; then
    if [ -z "${PREVIOUS_CURRENT:-}" ] || [ ! -d "$PREVIOUS_CURRENT" ]; then
      echo "rollback_current_release=unavailable_no_previous" >&2
      link_restored=0
    elif [ "${EIMEMORY_DEPLOY_FAIL_ROLLBACK_STAGE:-}" = "link" ] || \
       ! { ln -sfn "$PREVIOUS_CURRENT" "$CURRENT_LINK.next" && mv -Tf "$CURRENT_LINK.next" "$CURRENT_LINK"; }; then
      echo "rollback_step=restore_link status=failed" >&2
      link_restored=0
    else
      if ! _fsync_install_root; then
        echo "rollback_step=sync_link status=failed" >&2
        return 1
      fi
      if [ "$STORAGE_TRANSACTION_ACTIVE" = "1" ]; then
        if ! _update_storage_release_transaction rollback_link_restored \
          "$([ "$STORAGE_SNAPSHOT_READY" = "1" ] && printf 1 || printf 0)" \
          "$STORAGE_VACUUM_BACKUP"; then
          echo "rollback_step=mark_link_restored status=failed" >&2
          return 1
        fi
      fi
    fi
  fi
  if [ "$STORAGE_SNAPSHOT_READY" = "1" ] && [ "$rollback_mode" = "restore" ]; then
    # Restore all candidate durable writes before any metadata refresh or old
    # service start. This also covers code-only capability lifecycle updates.
    if ! _restore_storage_snapshot; then
      echo "rollback_step=storage_snapshot status=failed" >&2
      return 1
    fi
  fi
  if [ "$STORAGE_TRANSACTION_ACTIVE" = "1" ] && [ "$rollback_mode" = "restore" ]; then
    if ! _update_storage_release_transaction rollback_storage_restored \
      "$([ "$STORAGE_SNAPSHOT_READY" = "1" ] && printf 1 || printf 0)" \
      "$STORAGE_VACUUM_BACKUP"; then
      echo "rollback_step=mark_storage_restored status=failed" >&2
      return 1
    fi
  fi
  if [ "$STORAGE_SNAPSHOT_READY" = "1" ] && [ -n "$STORAGE_VACUUM_BACKUP" ]; then
    if ! _cleanup_storage_vacuum_backup; then
      echo "rollback_step=vacuum_backup_cleanup status=failed" >&2
      rollback_failed=1
    fi
  fi
  if [ "$link_restored" != "1" ]; then
    echo "rollback_current_release=failed" >&2
    return 1
  fi
  if [ "$USER_SYSTEMD_ENABLE_SERVICE" = "1" ] && command -v systemctl >/dev/null 2>&1; then
    if ! _refresh_openclaw_gateway_metadata "$REPO_DIR" "$PREVIOUS_COMMIT"; then
      echo "rollback_step=gateway_metadata status=failed" >&2
      rollback_failed=1
    fi
    if ! _install_current_runtime_metadata \
      "$PREVIOUS_CURRENT" "$PREVIOUS_COMMIT" "$REPO_DIR" 1; then
      echo "rollback_step=runtime_metadata status=failed" >&2
      rollback_failed=1
    fi
    if ! _install_openclaw_loop_compat_script "$PREVIOUS_CURRENT"; then
      echo "rollback_step=compat_script status=failed" >&2
      rollback_failed=1
    fi
    if ! _install_openclaw_bundled_bridge "$PREVIOUS_CURRENT" "$REPO_DIR"; then
      echo "rollback_step=external_bridge status=failed" >&2
      rollback_failed=1
    fi
    if ! _refresh_openclaw_plugin_registry; then
      echo "rollback_step=plugin_registry status=failed" >&2
      rollback_failed=1
    fi
  fi
  if [ "$STORAGE_TRANSACTION_ACTIVE" = "1" ] && \
     { [ "$rollback_mode" = "restore" ] || [ "${STORAGE_TRANSACTION_PHASE:-}" != "rollback_validating" ]; }; then
    if ! _update_storage_release_transaction rollback_metadata_ready \
      "$([ "$STORAGE_SNAPSHOT_READY" = "1" ] && printf 1 || printf 0)"; then
      echo "rollback_step=mark_metadata_ready status=failed" >&2
      return 1
    fi
  fi
  if [ "$rollback_failed" != "0" ]; then
    echo "rollback_current_release=failed" >&2
    return 1
  fi
  if [ "$STORAGE_TRANSACTION_ACTIVE" = "1" ]; then
    if ! _acquire_candidate_validation_lock; then
      echo "rollback_step=validation_lock status=failed" >&2
      return 1
    fi
    if ! _update_storage_release_transaction rollback_validating \
      "$([ "$STORAGE_SNAPSHOT_READY" = "1" ] && printf 1 || printf 0)"; then
      echo "rollback_step=mark_validating status=failed" >&2
      return 1
    fi
  fi
  if [ "$USER_SYSTEMD_ENABLE_SERVICE" = "1" ] && command -v systemctl >/dev/null 2>&1; then
    if ! _restart_current_services; then
      echo "rollback_step=selected_services_restart status=failed" >&2
      rollback_failed=1
    elif ! _verify_hermes_integration "$PREVIOUS_CURRENT" "$PREVIOUS_COMMIT"; then
      echo "rollback_step=hermes_verify status=failed" >&2
      rollback_failed=1
    elif ! _start_code_implementation_owner "$PREVIOUS_CURRENT"; then
      echo "rollback_step=code_implementation_owner status=failed" >&2
      rollback_failed=1
    fi
  fi
  if ! _inspect_openclaw_plugin_runtime "$PREVIOUS_CURRENT" "$REPO_DIR" "1"; then
    echo "rollback_step=plugin_runtime status=failed" >&2
    rollback_failed=1
  fi
  if ! _verify_effective_runtime_metadata "$PREVIOUS_COMMIT" "$PREVIOUS_CURRENT" "$REPO_DIR"; then
    echo "rollback_step=runtime_identity status=failed" >&2
    rollback_failed=1
  fi
  if [ "$USER_SYSTEMD_ENABLE_SERVICE" = "1" ]; then
    if ! _verify_release_health "$PREVIOUS_CURRENT" "$PREVIOUS_COMMIT"; then
      echo "rollback_step=previous_health status=failed" >&2
      rollback_failed=1
    fi
  fi
  if [ "$rollback_failed" != "0" ]; then
    echo "rollback_current_release=failed" >&2
    return 1
  fi
  if ! _resume_release_closure_reconcile; then
    echo "rollback_step=closure_watcher status=failed" >&2
    return 1
  fi
  if ! _restart_storage_writers; then
    echo "rollback_step=background_writers status=failed" >&2
    return 1
  fi
  if ! _start_managed_runtime_timers; then
    echo "rollback_step=managed_timers status=failed" >&2
    return 1
  fi
  if [ "$STORAGE_TRANSACTION_ACTIVE" = "1" ]; then
    if ! _update_storage_release_transaction rollback_validated \
      "$([ "$STORAGE_SNAPSHOT_READY" = "1" ] && printf 1 || printf 0)"; then
      echo "rollback_step=mark_validated status=failed" >&2
      return 1
    fi
    if ! _clear_storage_release_transaction; then
      echo "rollback_step=clear_transaction status=failed" >&2
      return 1
    fi
  fi
  if [ "$CURRENT_SWITCHED" = "1" ]; then
    echo "rollback_current_release=restored target=$PREVIOUS_CURRENT" >&2
  else
    echo "rollback_storage_release=restored_before_switch" >&2
  fi
}

if [[ ! "$COMMIT" =~ ^[0-9a-fA-F]{40}$ ]]; then
  echo "Commit must be a full 40-character SHA: $COMMIT" >&2
  exit 2
fi

if ! git -C "$REPO_DIR" rev-parse --verify "$COMMIT^{commit}" >/dev/null 2>&1; then
  echo "Unknown commit: $COMMIT" >&2
  exit 2
fi
_code_evolution_deploy_controls_match() {
  if [ "$DEPLOY_MODE" = "--recover-only" ]; then
    # Recovery intentionally uses the newer, committed repair controls, not
    # the failed release's buggy installer. It cannot produce a new receipt.
    git -C "$REPO_DIR" diff --quiet HEAD -- deploy
    return
  fi
  if git -C "$REPO_DIR" diff --quiet "$COMMIT" -- deploy; then
    return 0
  fi
  if [ "$EIMEMORY_CODE_EVOLUTION_TRANSACTION_MODE" != "1" ]; then
    return 1
  fi
  local base_commit changed_deploy_paths
  base_commit="$(git -C "$REPO_DIR" rev-parse HEAD)"
  if [ "$(git -C "$REPO_DIR" rev-parse "$COMMIT^")" != "$base_commit" ]; then
    return 1
  fi
  changed_deploy_paths="$(git -C "$REPO_DIR" diff --name-only "$COMMIT" -- deploy)"
  [ "$changed_deploy_paths" = "deploy/runtime_identity_policy.py" ]
}

if [ "$USER_SYSTEMD_ENABLE_SERVICE" = "1" ] && \
   ! _code_evolution_deploy_controls_match; then
  echo "Tracked deployment control files must match the target commit" >&2
  echo "fix: fast-forward the deploy checkout first: git -C $REPO_DIR merge --ff-only $COMMIT" >&2
  exit 2
fi
_reject_unsupported_system_rpc_owner

mkdir -p "$INSTALL_ROOT/releases"
if [ -L "$INSTALL_ROOT/releases" ] || [ -L "$RELEASE_DIR" ]; then
  echo "Unsafe symlink in immutable release path" >&2
  exit 2
fi
if [ "$(stat -c %u "$INSTALL_ROOT/releases")" != "$(id -u)" ]; then
  echo "Immutable releases root must be owned by the deployment user" >&2
  exit 2
fi
chmod 0700 "$INSTALL_ROOT/releases"
_acquire_storage_deploy_lock

PREVIOUS_CURRENT=""
PREVIOUS_COMMIT=""
BASELINE_PRIOR_COMMIT=""
if [ -e "$CURRENT_LINK" ] || [ -L "$CURRENT_LINK" ] || [ -d "$CURRENT_LINK" ]; then
  if ! PREVIOUS_CURRENT="$(realpath -e -- "$CURRENT_LINK" 2>/dev/null)"; then
    echo "Current release link is dangling or unresolvable: $CURRENT_LINK" >&2
    exit 2
  fi
  PREVIOUS_COMMIT="$(basename "$PREVIOUS_CURRENT")"
fi

STAGE_DIR=""
BACKUP_DIR=""
FINAL_REPLACED=0
CURRENT_SWITCHED=0
OPENCLAW_CONFIG_SWITCHED=0
OPENCLAW_CONFIG_RESTORED=1
COMMITTED=0
ROLLBACK_RESTORED=0
STORAGE_SNAPSHOT_READY=0
STORAGE_RESTORED=0
STORAGE_SNAPSHOT_MANIFEST_SHA256=""
STORAGE_VACUUM_BACKUP=""
STORAGE_WRITERS_CAPTURED=0
STORAGE_WRITERS_STOPPED=0
STORAGE_WRITERS_RELOADED=0
STORAGE_MIGRATION_REQUIRED=0
PRIOR_HEALTH_SNAPSHOT_FILE=""
STORAGE_TRANSACTION_ACTIVE=0

_ensure_runtime_dir "$EIMEMORY_ROOT" 0750
_resolve_openclaw_adapter
if [ "$DEPLOY_MODE" = "--recover-only" ] && \
   [ ! -e "$STORAGE_TRANSACTION_MARKER" ] && [ ! -L "$STORAGE_TRANSACTION_MARKER" ] && \
   [ ! -e "$STORAGE_TRANSACTION_CLEARING" ] && [ ! -L "$STORAGE_TRANSACTION_CLEARING" ] && \
   [ ! -e "$STORAGE_TRANSACTION_RECOVERY" ] && [ ! -L "$STORAGE_TRANSACTION_RECOVERY" ]; then
  echo "storage_release_recovery=failed no_pending_transaction" >&2
  exit 2
fi
_install_storage_release_guards
_reconcile_interrupted_storage_release
if [ -e "$CURRENT_LINK" ] || [ -L "$CURRENT_LINK" ] || [ -d "$CURRENT_LINK" ]; then
  PREVIOUS_CURRENT="$(realpath -e -- "$CURRENT_LINK")"
  PREVIOUS_COMMIT="$(basename "$PREVIOUS_CURRENT")"
fi
if [ "$DEPLOY_MODE" = "--recover-only" ]; then
  # Reconciliation has already restored cores before background writers.
  # Restarting them again here would race the resumed monitoring timers.
  _verify_effective_runtime_metadata "$PREVIOUS_COMMIT" "$PREVIOUS_CURRENT" "$REPO_DIR"
  _verify_release_health "$PREVIOUS_CURRENT" "$PREVIOUS_COMMIT"
  _resume_release_closure_reconcile
  _start_managed_runtime_timers
  echo "storage_release_recovery=verified commit=$PREVIOUS_COMMIT"
  exit 0
fi
BASELINE_PRIOR_COMMIT="$(_select_baseline_prior_commit)"

# The link can already name a rollback target because the forward installer
# never switched it, or because its failure trap restored it. A bound job must
# still capture/inherit the original writer set and request deferred restoration.
# This path never rebuilds or overwrites the serving immutable directory.
_run_managed_already_current() {
  [ -n "${EIMEMORY_RUNTIME_TRANSITION_JOB:-}" ] || return 0
  if [ -e "$STORAGE_TRANSACTION_MARKER" ] || [ -L "$STORAGE_TRANSACTION_MARKER" ] || \
     [ -e "$STORAGE_TRANSACTION_CLEARING" ] || [ -L "$STORAGE_TRANSACTION_CLEARING" ] || \
     [ -e "$STORAGE_TRANSACTION_RECOVERY" ] || [ -L "$STORAGE_TRANSACTION_RECOVERY" ]; then
    echo "managed_already_current=failed storage_recovery_pending" >&2
    return 2
  fi
  _stop_storage_writers || return $?
  _runtime_manager_phase publish || return $?
  _runtime_manager_phase activate || return $?
}

_finish_managed_already_current() {
  [ -n "${EIMEMORY_RUNTIME_TRANSITION_JOB:-}" ] || return 0
  _verify_release_health "$RELEASE_DIR" "$COMMIT" || return $?
  _record_deployment_receipt || return $?
  if [ "$EIMEMORY_CODE_EVOLUTION_TRANSACTION_MODE" = "1" ]; then
    _run_post_deploy_validation || return $?
  fi
  # This persists restore intent only. The independent worker, after physical
  # receipt/ledger readback, is the only caller allowed to finalize the resume.
  _restart_storage_writers || return $?
  echo "managed_already_current=technical_verified_restore_deferred"
  if [ "$EIMEMORY_CODE_EVOLUTION_TRANSACTION_MODE" != "1" ]; then
    # A reviewed revalidation still needs the original independent owner to
    # restore the captured units, validate business evidence and complete it.
    # The serving immutable directory is reused; no storage snapshot is built.
    COMMITTED=1
    trap - EXIT
    _release_candidate_validation_lock
    _release_storage_deploy_lock
    _run_post_deploy_validation || return $?
  fi
}

# Threat boundary: the deployment UID and its same-UID processes are trusted.
# This transaction rejects pre-existing links, other-UID writes, and partial
# failures. A hostile same-UID process requires a separate deployment account.
if { [ -e "$CURRENT_LINK" ] || [ -L "$CURRENT_LINK" ] || [ -d "$CURRENT_LINK" ]; } && \
   [[ -d "$RELEASE_DIR" && ! -L "$RELEASE_DIR" ]] && \
   "$PYTHON_BIN" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" -c \
   'from pathlib import Path; import sys; raise SystemExit(0 if Path(sys.argv[1]).resolve(strict=True) == Path(sys.argv[2]).resolve(strict=True) else 1)' \
  "$CURRENT_LINK" "$RELEASE_DIR"; then
  _clean_existing_release_and_validate_source
  "$PYTHON_BIN" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" "$REPO_DIR/deploy/clean_release_bytecode.py" \
    --verify-source-seal --release-dir "$RELEASE_DIR" --releases-root "$INSTALL_ROOT/releases" \
    --repo-root "$REPO_DIR" --commit "$COMMIT"
  _run_managed_already_current
  if [ "$PREVIOUS_COMMIT" = "$COMMIT" ]; then
    BASELINE_PRIOR_COMMIT="$(_find_prior_release_commit)"
  fi
  _provision_hermes_attestation
  _install_hermes_integration "$RELEASE_DIR" "$COMMIT" "$RELEASE_DIR"
  _install_code_implementation_owner_policy "$RELEASE_DIR"
  _restart_hermes_gateway
  _verify_effective_runtime_metadata "$COMMIT"
  _verify_hermes_integration "$RELEASE_DIR" "$COMMIT"
  _start_code_implementation_owner "$RELEASE_DIR"
  # The official replay imports release-bound Hermes plugins. Verify the
  # immutable tree afterwards so bytecode or other runtime artifacts cannot
  # appear after the technical release check and before the receipt.
  _verify_release_health "$RELEASE_DIR" "$COMMIT"
  _finish_managed_already_current
  echo "release=$RELEASE_DIR"
  echo "current=$CURRENT_LINK"
  echo "commit=$COMMIT"
  echo "already_current=1"
  exit 0
fi

if [ -e "$RELEASE_DIR" ]; then
  _clean_existing_release_and_validate_source
fi

if [ "$EIMEMORY_POST_SWITCH_GATES" = "1" ] && [ "$USER_SYSTEMD_ENABLE_SERVICE" = "1" ] && \
   [[ ! "$BASELINE_PRIOR_COMMIT" =~ ^[0-9a-fA-F]{40}$ ]]; then
  echo "Post-switch gates require a trusted prior immutable release commit" >&2
  exit 2
fi

STAGE_DIR="$(mktemp -d "$INSTALL_ROOT/releases/.eimemory-stage-${COMMIT}-XXXXXXXX")"
chmod 0700 "$STAGE_DIR"
cleanup_stage() {
  local exit_code=$?
  trap - EXIT
  set +e
  _deployment_timing "cleanup_started_exit_$exit_code"
  if [ "$(realpath -e -- "$CURRENT_LINK" 2>/dev/null)" = "$RELEASE_DIR" ]; then
    CURRENT_SWITCHED=1
  fi
  if [ "$COMMITTED" != "1" ] && \
     { [ "$CURRENT_SWITCHED" = "1" ] || [ "$STORAGE_SNAPSHOT_READY" = "1" ]; }; then
    if _rollback_current_release; then
      ROLLBACK_RESTORED=1
    else
      echo "rollback_preserved_failed_release=$RELEASE_DIR" >&2
    fi
  elif [ "$COMMITTED" != "1" ] && [ "$STORAGE_TRANSACTION_ACTIVE" = "1" ]; then
    if "$PYTHON_BIN" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" "$STORAGE_TRANSACTION_HELPER" abort-safe \
      --marker "$STORAGE_TRANSACTION_MARKER"; then
      if _clear_storage_release_transaction; then
        if ! _restart_storage_writers; then
          echo "rollback_step=partial_stop_restart status=failed" >&2
        fi
      else
        echo "storage_release_transaction=pre_destructive_abort_failed_closed clear_failed" >&2
      fi
    else
      echo "storage_release_transaction=pre_destructive_abort_failed_closed unsafe_marker" >&2
    fi
  elif [ "$COMMITTED" != "1" ] && [ "$STORAGE_WRITERS_STOPPED" = "1" ]; then
    if ! _restart_storage_writers; then
      echo "rollback_step=partial_stop_restart status=failed" >&2
    fi
  fi
  if [ "$COMMITTED" != "1" ] && [ "$OPENCLAW_CONFIG_SWITCHED" = "1" ] && \
     [ "$CURRENT_SWITCHED" != "1" ] && [ "$STORAGE_SNAPSHOT_READY" != "1" ]; then
    # Preflight/baseline can fail before a storage transaction exists. Never
    # delete a candidate while the optional adapter still points into it.
    OPENCLAW_CONFIG_RESTORED=0
    if [ -n "$PREVIOUS_CURRENT" ] && \
       _install_openclaw_bundled_bridge "$PREVIOUS_CURRENT" "$REPO_DIR" && \
       _refresh_openclaw_plugin_registry; then
      OPENCLAW_CONFIG_RESTORED=1
    else
      echo "rollback_preserved_failed_release=$RELEASE_DIR reason=adapter_config_restore_failed" >&2
    fi
  fi
  if [ "$COMMITTED" != "1" ] && [ "$FINAL_REPLACED" = "1" ] && \
     [ "$OPENCLAW_CONFIG_RESTORED" = "1" ] && \
     { { [ "$CURRENT_SWITCHED" != "1" ] && [ "$STORAGE_SNAPSHOT_READY" != "1" ]; } || \
       [ "$ROLLBACK_RESTORED" = "1" ]; }; then
    FAILED_DIR="$(mktemp -d "$INSTALL_ROOT/releases/.eimemory-stage-${COMMIT}-XXXXXXXX")"
    rmdir "$FAILED_DIR"
    mv -T "$RELEASE_DIR" "$FAILED_DIR" 2>/dev/null || true
    if [ -n "$BACKUP_DIR" ] && [ -e "$BACKUP_DIR" ]; then
      mv -T "$BACKUP_DIR" "$RELEASE_DIR" 2>/dev/null || true
    fi
    # A published candidate is incident evidence even when failure happened
    # before the next source checkpoint. Retire it; never erase it here.
    echo "source_evidence_preserved=$FAILED_DIR" >&2
  fi
  if [ -n "${STAGE_DIR:-}" ] && [ -e "$STAGE_DIR" ]; then
    if [ "${PRESERVE_FAILED_SOURCE:-0}" = "1" ]; then
      echo "source_evidence_preserved=$STAGE_DIR" >&2
    else
      "$PYTHON_BIN" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" "$REPO_DIR/deploy/clean_release_bytecode.py" \
        --remove-stage --release-dir "$STAGE_DIR" --releases-root "$INSTALL_ROOT/releases" || true
    fi
  fi
  if [ -n "${PRIOR_HEALTH_SNAPSHOT_FILE:-}" ]; then
    rm -f -- "$PRIOR_HEALTH_SNAPSHOT_FILE"
  fi
  exit "$exit_code"
}
trap cleanup_stage EXIT

if [ "${EIMEMORY_CONTROL_PLANE:-}" = user ] && \
   { [ -e "$USER_CONTROL_STATE/prepared-releases/$COMMIT.json" ] || [ -L "$USER_CONTROL_STATE/prepared-releases/$COMMIT.json" ]; }; then
  if ! "$PYTHON_BIN" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" "$REPO_DIR/deploy/prepare_user_release.py" verify \
       --repository-root "$REPO_DIR" --commit "$COMMIT" --releases-root "$INSTALL_ROOT/releases"; then
    echo "prepared_user_release=verification_failed" >&2
    exit 2
  fi
  rmdir -- "$STAGE_DIR"
  STAGE_DIR=""
  _source_checkpoint "$RELEASE_DIR" prepared_release_reused
else
git -C "$REPO_DIR" archive "$COMMIT" | tar -C "$STAGE_DIR" -xf -

"$PYTHON_BIN" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" "$STAGE_DIR/deploy/clean_release_bytecode.py" \
  --validate-source --allow-stage \
  --release-dir "$STAGE_DIR" \
  --releases-root "$INSTALL_ROOT/releases" \
  --repo-root "$REPO_DIR" \
  --commit "$COMMIT"

"$PYTHON_BIN" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" -m venv --clear "$STAGE_DIR/.venv"

"$STAGE_DIR/.venv/bin/python" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" -m pip install --no-compile --no-deps "$STAGE_DIR"
# Managed releases include the native Hermes configuration reader even when
# Hermes runs in its own interpreter. Never borrow that interpreter's packages.
"$STAGE_DIR/.venv/bin/python" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" -m pip install --no-compile "$STAGE_DIR[hermes]"
if [ "${EIMEMORY_INSTALL_POSTGRES_EXTRA+x}" != "x" ]; then
  EIMEMORY_INSTALL_POSTGRES_EXTRA=0
  if [ -n "${PREVIOUS_CURRENT:-}" ] && [ -x "$PREVIOUS_CURRENT/.venv/bin/python" ]; then
    # Preserve the prior release's optional driver without importing its code
    # or reading service environment files containing connection credentials.
    EIMEMORY_INSTALL_POSTGRES_EXTRA="$("$PREVIOUS_CURRENT/.venv/bin/python" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" -c \
      'import importlib.util; print(int(importlib.util.find_spec("psycopg") is not None))')"
  fi
fi
case "$EIMEMORY_INSTALL_POSTGRES_EXTRA" in
  0|1) ;;
  *) echo "EIMEMORY_INSTALL_POSTGRES_EXTRA must be 0 or 1." >&2; exit 2 ;;
esac
if [ "$EIMEMORY_INSTALL_POSTGRES_EXTRA" = "1" ]; then
  "$STAGE_DIR/.venv/bin/python" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" -m pip install --no-compile "$STAGE_DIR[postgres]"
fi
if [ "${EIMEMORY_INSTALL_PDF_EXTRA+x}" != "x" ]; then
  EIMEMORY_INSTALL_PDF_EXTRA=0
  if [ -n "${PREVIOUS_CURRENT:-}" ] && [ -x "$PREVIOUS_CURRENT/.venv/bin/python" ]; then
    # Preserve the prior release's optional PDF parser without importing its code
    # or reading service environment files containing connection credentials.
    EIMEMORY_INSTALL_PDF_EXTRA="$("$PREVIOUS_CURRENT/.venv/bin/python" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" -c \
      'import importlib.util; print(int(importlib.util.find_spec("pypdf") is not None))')"
  fi
fi
case "$EIMEMORY_INSTALL_PDF_EXTRA" in
  0|1) ;;
  *) echo "EIMEMORY_INSTALL_PDF_EXTRA must be 0 or 1." >&2; exit 2 ;;
esac
if [ "$EIMEMORY_INSTALL_PDF_EXTRA" = "1" ]; then
  "$STAGE_DIR/.venv/bin/python" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" -m pip install --no-compile "$STAGE_DIR[pdf]"
fi
"$STAGE_DIR/.venv/bin/python" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" -m pip check
if ! "$STAGE_DIR/.venv/bin/python" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" -c \
    'import yaml; from packaging.requirements import Requirement; assert callable(yaml.safe_load) and callable(Requirement)' >/dev/null 2>&1; then
  echo "hermes_dependency=failed staged_import" >&2
  exit 2
fi
if [ "$EIMEMORY_INSTALL_POSTGRES_EXTRA" = "1" ]; then
  if ! "$STAGE_DIR/.venv/bin/python" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" -c \
      'import psycopg; from psycopg.rows import dict_row' >/dev/null 2>&1; then
    echo "postgres_dependency=failed staged_import" >&2
    exit 2
  fi
fi
if [ "$EIMEMORY_INSTALL_PDF_EXTRA" = "1" ]; then
  if ! "$STAGE_DIR/.venv/bin/python" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" -c \
      'import pypdf' >/dev/null 2>&1; then
    echo "pdf_dependency=failed staged_import" >&2
    exit 2
  fi
fi
_source_checkpoint "$STAGE_DIR" build_outputs_checked
"$PYTHON_BIN" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" "$REPO_DIR/deploy/verify_python_sources.py" --root "$STAGE_DIR/eimemory"
_source_checkpoint "$STAGE_DIR" stage_built

if [ -e "$RELEASE_DIR" ]; then
  BACKUP_DIR="$(mktemp -d "$INSTALL_ROOT/releases/.eimemory-backup-${COMMIT}-XXXXXXXX")"
  rmdir "$BACKUP_DIR"
  mv -T "$RELEASE_DIR" "$BACKUP_DIR"
fi
OLD_STAGE_PATH="$STAGE_DIR"
if ! mv -T "$STAGE_DIR" "$RELEASE_DIR"; then
  if [ -n "$BACKUP_DIR" ] && [ -e "$BACKUP_DIR" ]; then
    mv -T "$BACKUP_DIR" "$RELEASE_DIR"
  fi
  exit 2
fi
STAGE_DIR=""
FINAL_REPLACED=1

"$PYTHON_BIN" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" "$RELEASE_DIR/deploy/clean_release_bytecode.py" \
  --relocate-venv \
  --release-dir "$RELEASE_DIR" \
  --releases-root "$INSTALL_ROOT/releases" \
  --from-stage "$OLD_STAGE_PATH" \
  --to-release "$RELEASE_DIR"
for console_script in eimemory eimemory-qmd pip pip3; do
  if [ -f "$RELEASE_DIR/.venv/bin/$console_script" ] && \
     head -n 1 "$RELEASE_DIR/.venv/bin/$console_script" | grep -F "$OLD_STAGE_PATH" >/dev/null; then
    echo "Virtualenv script still references staging path: $console_script" >&2
    exit 2
  fi
done
"$RELEASE_DIR/.venv/bin/python" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" "$RELEASE_DIR/.venv/bin/eimemory" --help >/dev/null
fi
_source_checkpoint "$RELEASE_DIR" console_verified
"$PYTHON_BIN" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" "$REPO_DIR/deploy/clean_release_bytecode.py" \
  --seal-source --release-dir "$RELEASE_DIR" --releases-root "$INSTALL_ROOT/releases" \
  --repo-root "$REPO_DIR" --commit "$COMMIT"
_preflight_release_readonly
_preflight_research_review_configuration
_preflight_user_control_plane_commits
_preflight_candidate_runtime_metadata
_deployment_timing candidate_preparation_complete

chmod 0755 "$INSTALL_ROOT" 2>/dev/null || true
_ensure_runtime_dir "$EIMEMORY_ROOT" 0750
_ensure_runtime_dir "$EIMEMORY_CONFIG_DIR" 0750
_ensure_runtime_dir "$EIMEMORY_LOG_DIR" 0750
"$PYTHON_BIN" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" "$RELEASE_DIR/deploy/ensure_rpc_auth.py" \
  --path "$EIMEMORY_CONFIG_DIR/rpc.env" \
  --user "$SERVICE_USER" \
  --group "$SERVICE_GROUP"
_provision_evidence_receipt_key
_provision_hermes_attestation
if _openclaw_is_enabled; then
  "$PYTHON_BIN" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" "$RELEASE_DIR/deploy/ensure_openclaw_bridge_config.py" \
    --path "$OPENCLAW_LOOP_CONFIG_PATH"
  # Explicit immutable external source; upstream bundled/private boundaries
  # remain intact. Validate compatibility before baseline work or stopping IO.
  OPENCLAW_CONFIG_SWITCHED=1
  _install_openclaw_bundled_bridge "$RELEASE_DIR"
  _preflight_openclaw_adapter
fi

_observe_pre_switch_l5
# Recheck mutable live identity immediately before beginning the storage
# transaction; earlier private rendering never replaces publication checks.
_preflight_user_control_plane_commits
_deployment_timing cutover_preflight_complete
_prepare_storage_for_release
_retire_system_rpc_unit

ln -sfn "$RELEASE_DIR" "$CURRENT_LINK.next"
mv -Tf "$CURRENT_LINK.next" "$CURRENT_LINK"
CURRENT_SWITCHED=1
_deployment_timing current_link_switched
_fsync_install_root
if [ "$STORAGE_TRANSACTION_ACTIVE" = "1" ]; then
  _update_storage_release_transaction current_switched 1 "$STORAGE_VACUUM_BACKUP"
fi
_install_candidate_runtime_metadata
_deployment_timing candidate_metadata_published
_source_checkpoint "$RELEASE_DIR" metadata_installed
if [ "$STORAGE_TRANSACTION_ACTIVE" = "1" ]; then
  _update_storage_release_transaction metadata_ready 1 "$STORAGE_VACUUM_BACKUP"
  # The guard permits only the exact candidate in this phase. Keep the sealed
  # rollback identity durable until every mandatory candidate gate has passed.
  _acquire_candidate_validation_lock
  _update_storage_release_transaction candidate_validating 1 "$STORAGE_VACUUM_BACKUP"
fi
_maybe_fail_stage registry
_restart_current_services
_deployment_timing core_services_ready
_source_checkpoint "$RELEASE_DIR" services_started
_verify_effective_runtime_metadata "$COMMIT"
_maybe_fail_stage rpc_restart
if [ "$USER_SYSTEMD_ENABLE_SERVICE" = "1" ] && command -v systemctl >/dev/null 2>&1; then
  _inspect_openclaw_plugin_runtime
fi
_maybe_fail_stage gateway_restart
_verify_hermes_integration "$RELEASE_DIR" "$COMMIT"
_source_checkpoint "$RELEASE_DIR" hermes_verified
_start_code_implementation_owner "$RELEASE_DIR"
_verify_release_health "$RELEASE_DIR" "$COMMIT"
_source_checkpoint "$RELEASE_DIR" health_verified
_maybe_fail_stage health
# Persistent watch timers can dispatch immediately. Publish and re-read the
# current immutable receipt before restoring background writers or the receipt
# watcher. Failure is still inside the original rollback-protected transaction.
_record_deployment_receipt
_maybe_fail_stage receipt
# No core restarts or watcher pauses may follow background writer restoration.
_resume_release_closure_reconcile
if [ "$STORAGE_WRITERS_STOPPED" = "1" ] && \
   [ "$EIMEMORY_CODE_EVOLUTION_TRANSACTION_MODE" != "1" ]; then
  _restart_storage_writers
fi
_maybe_fail_stage storage_writer_restart
_run_openclaw_loop_deploy_verify "$RELEASE_DIR"
_maybe_fail_stage final_health
# Receipt-path watching must resume before the long post-switch closure.
# Leaving it stopped until after `learn release-closure` made timer-monitor
# fail and blocked the only automatic reconcile path for current-commit
# Feishu receipts.
if ! _resume_release_closure_reconcile; then
  echo "warning: release-closure path resume pending retry" >&2
fi
if [ "$EIMEMORY_CODE_EVOLUTION_TRANSACTION_MODE" = "1" ]; then
  if ! _run_post_deploy_validation; then
    echo "code_evolution_commit=blocked post_deploy_validation_failed" >&2
    exit 2
  fi
  if ! _resume_release_closure_reconcile; then
    echo "code_evolution_commit=blocked release_closure_reconcile_failed" >&2
    exit 2
  fi
fi
if [ "$STORAGE_TRANSACTION_ACTIVE" = "1" ]; then
  _update_storage_release_transaction candidate_validated 1 "$STORAGE_VACUUM_BACKUP"
  _clear_storage_release_transaction
fi
COMMITTED=1
echo "technical_commit_complete=1"
# Disk hygiene: keep newest N releases/snapshots plus current and rollback target.
if [ "${EIMEMORY_RELEASE_ROTATION:-1}" = "1" ] && [ -f "$RELEASE_DIR/deploy/rotate_releases.py" ]; then
  if ! "$PYTHON_BIN" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" "$RELEASE_DIR/deploy/rotate_releases.py" \
      --releases-root "$INSTALL_ROOT/releases" \
      --snapshot-root "$EIMEMORY_STORAGE_SNAPSHOT_ROOT" \
      --current-commit "$COMMIT" --previous-commit "${PREVIOUS_COMMIT:-}"; then
    echo "release_rotation=degraded" >&2
  fi
fi
if [ "$USER_SYSTEMD_ENABLE_SERVICE" = "1" ] && \
   [ -f "$RELEASE_DIR/deploy/systemd/eimemory-vector-sync.timer" ]; then
  if ! _runtime_manager_enabled; then _user_systemctl start eimemory-vector-sync.timer; fi
fi
trap - EXIT
if [ "$EIMEMORY_CODE_EVOLUTION_TRANSACTION_MODE" = "1" ] && \
   [ "$STORAGE_WRITERS_STOPPED" = "1" ]; then
  # The strict owner must finish candidate admission without an autonomous
  # watcher racing the same transaction. Core RPC/gateway services are already
  # live; resume the captured background writers only after the storage commit
  # is durable. A restart failure is observable and retryable, but must not
  # misreport a technically committed candidate as rolled back.
  if ! _restart_storage_writers; then
    echo "warning: strict deployment background writer resume pending retry" >&2
  fi
fi
if ! _start_managed_runtime_timers; then
  echo "warning: managed runtime timer resume pending retry" >&2
fi
if ! _cleanup_storage_vacuum_backup; then
  echo "warning: unable to remove storage vacuum backup after commit" >&2
fi
if ! _prune_storage_snapshots; then
  echo "warning: unable to prune storage snapshots after commit" >&2
fi
# Technical commit is durable. Do not keep the global install lock across
# the long post-switch business closure, or the next immutable release
# cannot start until learn release-closure finishes scanning sqlite.
_release_candidate_validation_lock
_release_storage_deploy_lock
if [ -n "$BACKUP_DIR" ] && [ -e "$BACKUP_DIR" ]; then
  "$PYTHON_BIN" -I -B -X pycache_prefix="$CONTROL_PYCACHE_PREFIX" "$REPO_DIR/deploy/clean_release_bytecode.py" \
    --remove-stage --release-dir "$BACKUP_DIR" --releases-root "$INSTALL_ROOT/releases" || \
    echo "warning: unable to remove prior release backup: $BACKUP_DIR" >&2
fi

if [ "$(id -u)" -eq 0 ] && id "$SERVICE_USER" >/dev/null 2>&1; then
  chown -h "$SERVICE_USER:$SERVICE_GROUP" "$CURRENT_LINK" 2>/dev/null || true
fi
if [ "$EIMEMORY_CODE_EVOLUTION_TRANSACTION_MODE" != "1" ]; then
  _source_checkpoint "$RELEASE_DIR" before_business_closure
  _run_post_deploy_validation
  _resume_release_closure_reconcile
fi
_source_checkpoint "$RELEASE_DIR" after_business_closure

echo "business_closure_outcome=$BUSINESS_CLOSURE_OUTCOME"
echo "release=$RELEASE_DIR"
echo "current=$CURRENT_LINK"
echo "commit=$COMMIT"
echo "service_user=$SERVICE_USER"
echo "user_systemd_unit=$USER_SYSTEMD_DIR/eimemory-rpc.service"
