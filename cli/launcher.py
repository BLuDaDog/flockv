#!/usr/bin/env python3
"""
FlockV OS - Manifest-Driven Cluster Orchestrator
Executed inside the ephemeral host bootstrap container.
Strict Zero-Default Fail-Fast Multi-Instance Architecture.
"""

import os
import sys
import json
import re
import secrets as _secrets_mod
import shutil
import subprocess
from pathlib import Path

CONTAINER_ROOT = Path("/flockvos") if Path("/flockvos").exists() else Path(__file__).resolve().parent.parent
SUBSTRATES_DIR = CONTAINER_ROOT / "substrate"
if str(CONTAINER_ROOT) not in sys.path:
    sys.path.insert(0, str(CONTAINER_ROOT))


def load_flock_env():
    """Loads flock.env without overriding variables already exported in caller environment."""
    candidates = [
        Path("/flockvos/flock.env"),
        CONTAINER_ROOT / "flock.env",
        Path(__file__).resolve().parent.parent / "flock.env",
        Path("flock.env"),
    ]
    for env_path in candidates:
        if env_path.is_file():
            try:
                with open(env_path, "r", encoding="utf-8") as f:
                    for line in f:
                        line = line.strip()
                        if not line or line.startswith("#") or "=" not in line:
                            continue
                        k, v = line.split("=", 1)
                        k = k.strip()
                        v = v.strip().strip("'\"")
                        os.environ.setdefault(k, v)
                break
            except Exception as e:
                print(f"[!] Warning: Failed reading {env_path}: {e}", file=sys.stderr)


# Load environment before checking configuration
load_flock_env()

# Strict Fail-Fast Validation of Required Configuration
REQUIRED_VARS = [
    "FLOCK_INSTANCE",
    "FLOCK_HOST_ROOT",
    "FLOCK_IPC_DIR",
    "FLOCK_PORT_OFFSET",
    "FLOCK_HF_CACHE_DIR",
]
for var in REQUIRED_VARS:
    val = os.environ.get(var)
    if not val:
        sys.exit(f"[!] Error: Required configuration variable '{var}' is missing or empty. Aborting.")

INSTANCE = os.environ["FLOCK_INSTANCE"]
HOST_ROOT = os.environ["FLOCK_HOST_ROOT"]
IPC_DIR = os.environ["FLOCK_IPC_DIR"]
GAMESERVER_DIR = (os.environ.get("FLOCK_GAMESERVER_DIR") or "").strip()
HF_CACHE_DIR = os.environ["FLOCK_HF_CACHE_DIR"]
try:
    PORT_OFFSET = int(os.environ["FLOCK_PORT_OFFSET"])
except ValueError:
    sys.exit(f"[!] Error: FLOCK_PORT_OFFSET must be an integer, got: {os.environ['FLOCK_PORT_OFFSET']}")

DEFAULT_IMAGE = os.environ.get("FLOCK_CORE_IMAGE", "flock-core-python:latest")


def resolve_oci_runtime() -> str:
    explicit = os.environ.get("FLOCK_CONTAINER_RUNTIME")
    if explicit:
        return explicit
    for b in ("docker", "podman", "nerdctl"):
        if shutil.which(b):
            return b
    sys.exit("[!] Error: No OCI container engine CLI found.")


def load_manifests() -> list[dict]:
    manifests = []
    if not SUBSTRATES_DIR.exists():
        sys.exit(f"[!] Substrates directory not found at: {SUBSTRATES_DIR}")

    for p in sorted(SUBSTRATES_DIR.iterdir()):
        m_file = p / "manifest.json"
        if p.is_dir() and m_file.exists():
            try:
                with open(m_file, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    data["_slug"] = data.get("slug", p.name)
                    manifests.append(data)
            except Exception as e:
                print(f"[!] Warning: Failed parsing {m_file}: {e}")

    manifests.sort(key=lambda m: m.get("tier", 3))
    return manifests


def _expand_str(val: str) -> str:
    s = val.replace("${FLOCK_INSTANCE}", INSTANCE).replace("${INSTANCE}", INSTANCE)
    s = s.replace("${FLOCK_HOST_ROOT}", HOST_ROOT).replace("${ROOT}", HOST_ROOT)
    s = s.replace("${FLOCK_IPC_DIR}", IPC_DIR).replace("${IPC_DIR}", IPC_DIR)
    s = s.replace("${FLOCK_GAMESERVER_DIR}", GAMESERVER_DIR)
    s = s.replace("${FLOCK_HF_CACHE_DIR}", HF_CACHE_DIR)
    s = os.path.expandvars(s)
    if re.search(r"\$\{[A-Za-z0-9_]+\}", s):
        raise SystemExit(f"[!] Error: Unresolved environment placeholder in manifest value: {s!r}")
    return s


def _expand_mount_source(mount: dict) -> str:
    """Resolve a manifest mount source, using fallback_source when optional source env is empty."""
    raw_src = str(mount.get("source") or "")
    exp = _expand_str(raw_src).strip()
    if not exp and mount.get("fallback_source"):
        exp = _expand_str(str(mount["fallback_source"])).strip()
    return exp


def _optional_mount_file_exists(mount: dict, expanded_host_src: str) -> bool:
    """Return True iff an optional mount's regular file source exists locally (never a directory)."""
    raw_src = str(mount.get("source") or "")
    root = _resolve_runtime_root()
    if raw_src.startswith("${ROOT}/"):
        check_path = root / raw_src[len("${ROOT}/"):]
        return check_path.is_file()
    return bool(expanded_host_src) and os.path.isfile(expanded_host_src)


def _resolve_ipc_probe_dir() -> str:
    if os.path.isdir(IPC_DIR):
        return IPC_DIR
    if os.path.isdir("/tmp/flock_ipc"):
        return "/tmp/flock_ipc"
    return IPC_DIR


def _inspect_container(runtime_bin: str, container_name: str) -> dict | None:
    import json as _json

    proc = subprocess.run([runtime_bin, "inspect", container_name], capture_output=True, text=True)
    if proc.returncode != 0 or not proc.stdout.strip():
        return None
    try:
        parsed = _json.loads(proc.stdout)
    except Exception:
        return None
    if isinstance(parsed, list) and parsed and isinstance(parsed[0], dict):
        return parsed[0]
    if isinstance(parsed, dict):
        return parsed
    return None


def _tail_container_logs(runtime_bin: str, container_name: str, lines: int = 40) -> str:
    proc = subprocess.run([runtime_bin, "logs", "--tail", str(lines), container_name], capture_output=True, text=True)
    combined = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()
    return combined or "(no container logs available)"


def _validate_mount_sources(runtime: dict) -> None:
    repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    for mount in runtime.get("mounts", []):
        raw_src = str(mount.get("source", ""))
        tgt = str(mount.get("target", ""))
        exp_src = _expand_mount_source(mount)
        if not tgt.startswith("/docker-entrypoint-initdb.d/"):
            continue
        if os.path.isdir(exp_src):
            raise SystemExit(
                f"[!] Init SQL mount source is a directory instead of a file: {exp_src}. "
                "Remove the directory and run ./fos release."
            )
        repo_candidate = ""
        if raw_src.startswith("${ROOT}/"):
            repo_candidate = os.path.join(repo_root, raw_src[len("${ROOT}/"):])
        if not (os.path.isfile(exp_src) or (repo_candidate and os.path.isfile(repo_candidate))):
            raise SystemExit(
                f"[!] Missing required Postgres init schema file for {tgt}: {exp_src}. "
                "Run ./fos release to generate substrate/database/schema/init.sql before booting."
            )


def _build_run_command(runtime_bin: str, net_name: str, m: dict) -> tuple[list[str], str, str]:
    slug = m["_slug"]
    container_name = f"{INSTANCE}_{slug}"
    runtime = m.get("runtime", {})
    image = runtime.get("image", DEFAULT_IMAGE)
    is_uds = "command" not in runtime

    _validate_mount_sources(runtime)

    cmd = [
        runtime_bin, "run", "-d",
        "--name", container_name,
        "--network", net_name,
        "--restart", "unless-stopped",
        "--label", f"flock.instance={INSTANCE}",
    ]
    if is_uds:
        _ipc_targets: list[str] = []
        for _dst in (IPC_DIR, "/tmp/flock_ipc", "/ipc"):
            _norm = os.path.normpath(_dst)
            if _norm not in _ipc_targets:
                _ipc_targets.append(_norm)
                cmd.extend(["-v", f"{IPC_DIR}:{_norm}:rw"])

    # Network aliases for sovereign infrastructure containers
    if slug == "postgres":
        cmd.extend(["--network-alias", "postgres", "--network-alias", f"{INSTANCE}_postgres"])
    elif slug == "ekv":
        cmd.extend(["--network-alias", "ekv", "--network-alias", f"{INSTANCE}_ekv"])

    # Dynamic port exposure with offset (supports optional host_ip:host_port:container_port)
    for port in runtime.get("ports", []):
        if isinstance(port, str) and ":" in port:
            parts = port.split(":")
            if len(parts) == 3:
                host_ip, h_port, c_port = parts
                bound_h = str(int(h_port) + PORT_OFFSET)
                cmd.extend(["-p", f"{host_ip}:{bound_h}:{c_port}"])
            elif len(parts) == 2:
                h_port, c_port = parts
                bound_h = str(int(h_port) + PORT_OFFSET)
                cmd.extend(["-p", f"{bound_h}:{c_port}"])
            else:
                cmd.extend(["-p", str(port)])
        else:
            cmd.extend(["-p", str(port)])

    # Pass instance configuration variables into every substrate container (deduplicated with manifest env)
    env_map: dict[str, str] = {
        "FLOCK_INSTANCE": INSTANCE,
        "FLOCK_HOST_ROOT": HOST_ROOT,
        "FLOCK_IPC_DIR": IPC_DIR,
        "FLOCK_PORT_OFFSET": str(PORT_OFFSET),
    }
    if os.environ.get("FLOCK_INFERENCE_MANAGE_CONTAINERS"):
        env_map["FLOCK_INFERENCE_MANAGE_CONTAINERS"] = os.environ["FLOCK_INFERENCE_MANAGE_CONTAINERS"]
    if slug == "workflow" and os.environ.get("FLOCK_CADDY_ACME_EMAIL", "").strip():
        env_map["FLOCK_CADDY_ACME_EMAIL"] = os.environ["FLOCK_CADDY_ACME_EMAIL"].strip()

    # Dynamic environment variables from manifest with variable expansion
    for env_k, env_v in runtime.get("environment", {}).items():
        env_map[env_k] = _expand_str(str(env_v))

    for env_k, env_v in env_map.items():
        cmd.extend(["-e", f"{env_k}={env_v}"])

    # Dynamic mounts mapped to host root (optional mounts attach strictly when regular file exists)
    for mount in runtime.get("mounts", []):
        src = _expand_mount_source(mount)
        if mount.get("optional") is True and not _optional_mount_file_exists(mount, src):
            continue
        tgt = mount["target"]
        mode = mount.get("mode", "rw")
        cmd.extend(["-v", f"{src}:{tgt}:{mode}"])

    # Execute container command or run default substrate daemon with scoped code mounts (no secrets/)
    if "command" in runtime:
        cmd.append(image)
        if runtime["command"]:
            cmd.extend(runtime["command"])
    else:
        for code_dir in ("sdk", "substrate", "cli", "domains", "tests"):
            cmd.extend(["-v", f"{HOST_ROOT}/{code_dir}:/flockvos/{code_dir}:ro"])
        cmd.extend([
            "-w", "/flockvos",
            "-e", "PYTHONPATH=/flockvos",
            image,
            "python3", "-m", "substrate.daemon", slug
        ])

    return cmd, container_name, image


def _container_needs_s3_recreate(
    existing: dict,
    m: dict,
    *,
    expected_image_id: str | None = None,
) -> bool:
    """Detect security/mount/port/env/image drift requiring container recreation during S3 upgrade."""
    slug = m["_slug"]
    runtime = m.get("runtime", {})
    is_uds = "command" not in runtime
    if expected_image_id:
        running_image_id = str(existing.get("Image") or "").strip()
        if running_image_id != expected_image_id:
            return True
    hcfg = existing.get("HostConfig") or {}
    binds = hcfg.get("Binds")
    if not isinstance(binds, list):
        return False

    if slug in ("postgres", "ekv"):
        for b in binds:
            b_s = str(b)
            if ":/ipc:" in b_s or ":/tmp/flock_ipc:" in b_s or f":{IPC_DIR}:" in b_s:
                return True
        pb = hcfg.get("PortBindings") or {}
        if isinstance(pb, dict) and pb:
            for cport_key, entries in pb.items():
                for ent in entries or []:
                    if isinstance(ent, dict) and str(ent.get("HostIp") or "").strip() != "127.0.0.1":
                        return True
    elif is_uds:
        for b in binds:
            b_s = str(b)
            if b_s.endswith(":/flockvos:ro") or b_s.endswith(":/flockvos:rw"):
                return True

    existing_targets_to_src: dict[str, str] = {}
    for b in binds:
        parts = str(b).split(":", 2)
        if len(parts) >= 2 and parts[1]:
            existing_targets_to_src[parts[1]] = parts[0]

    for mount in runtime.get("mounts", []):
        tgt = str(mount.get("target") or "")
        if not tgt:
            continue
        if tgt not in existing_targets_to_src:
            return True
        if is_uds:
            exp_src = _expand_mount_source(mount)
            if os.path.normpath(existing_targets_to_src[tgt]) != os.path.normpath(exp_src):
                return True

    if is_uds:
        env_items = (existing.get("Config") or {}).get("Env")
        if isinstance(env_items, list):
            existing_env: dict[str, str] = {}
            for item in env_items:
                if isinstance(item, str) and "=" in item:
                    ek, ev = item.split("=", 1)
                    existing_env[ek] = ev
            for env_k, env_v in (runtime.get("environment") or {}).items():
                if existing_env.get(env_k) != _expand_str(str(env_v)):
                    return True

    return False


def _ensure_tier_container(runtime_bin: str, net_name: str, m: dict, *, recreate: bool, ipc_probe_dir: str) -> tuple[str, bool]:
    """Ensure container exists and is running cleanly. Returns (container_name, was_already_running)."""
    slug = m["_slug"]
    tier = m.get("tier", 3)
    runtime = m.get("runtime", {})
    cmd, container_name, image = _build_run_command(runtime_bin, net_name, m)
    is_uds = "command" not in runtime

    existing = _inspect_container(runtime_bin, container_name)
    exp_image_id: str | None = None
    if existing is not None:
        img_proc = subprocess.run(
            [runtime_bin, "image", "inspect", image, "--format", "{{.Id}}"],
            capture_output=True,
            text=True,
        )
        if img_proc.returncode == 0 and img_proc.stdout.strip():
            exp_image_id = img_proc.stdout.strip()
    needs_s3_recreate = bool(
        existing is not None
        and _container_needs_s3_recreate(existing, m, expected_image_id=exp_image_id)
    )
    if existing is not None and not recreate and not needs_s3_recreate:
        config = existing.get("Config") or {}
        state = existing.get("State") or {}
        existing_image = str(config.get("Image") or "")
        status = str(state.get("Status") or "").lower()
        running = bool(state.get("Running", False))

        if existing_image == image:
            if running and status == "running":
                print(f"  [=] Running Tier {tier}: {container_name}")
                return container_name, True
            if status == "paused":
                print(f"  [↻] Unpausing Tier {tier}: {container_name}")
                subprocess.run([runtime_bin, "unpause", container_name], check=True)
                return container_name, False
            if status in ("exited", "created", "stopped"):
                print(f"  [↻] Starting stopped Tier {tier}: {container_name}")
                if is_uds:
                    stale_sock = os.path.join(ipc_probe_dir, f"{slug}.sock")
                    try:
                        os.unlink(stale_sock)
                    except FileNotFoundError:
                        pass
                restart_name = str(((existing.get("HostConfig") or {}).get("RestartPolicy") or {}).get("Name") or "").lower()
                if restart_name != "unless-stopped":
                    subprocess.run([runtime_bin, "update", "--restart", "unless-stopped", container_name], capture_output=True)
                subprocess.run([runtime_bin, "start", container_name], check=True)
                return container_name, False

    print(f"  [+] Spawning Tier {tier}: {container_name}")
    if is_uds:
        stale_sock = os.path.join(ipc_probe_dir, f"{slug}.sock")
        try:
            os.unlink(stale_sock)
        except FileNotFoundError:
            pass
    if existing is not None or recreate:
        subprocess.run([runtime_bin, "rm", "-f", container_name], capture_output=True)
    subprocess.run(cmd, check=True)
    return container_name, False


def _wait_postgres_ready(runtime_bin: str, container_name: str, timeout_sec: float = 120.0) -> None:
    import time as _time

    deadline = _time.monotonic() + timeout_sec
    last_err = ""
    while _time.monotonic() < deadline:
        proc = subprocess.run(
            [
                runtime_bin, "exec", container_name, "sh", "-lc",
                "pg_isready -h 127.0.0.1 -p 5432 -U flock -d flock >/dev/null 2>&1 "
                "&& psql -h 127.0.0.1 -p 5432 -U flock -d flock -tAc 'SELECT 1' 2>/dev/null | grep -qx '1'"
            ],
            capture_output=True,
            text=True,
        )
        if proc.returncode == 0:
            print(f"  [✓] Postgres ready: {container_name}")
            return
        last_err = (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()
        info = _inspect_container(runtime_bin, container_name)
        if info is not None:
            status = str((info.get("State") or {}).get("Status") or "").lower()
            if status in ("exited", "dead"):
                logs = _tail_container_logs(runtime_bin, container_name)
                raise SystemExit(f"[!] Postgres container {container_name} exited prematurely ({status}).\n{logs}")
        _time.sleep(0.5)
    logs = _tail_container_logs(runtime_bin, container_name)
    raise SystemExit(f"[!] Timed out waiting for Postgres {container_name} ({timeout_sec}s): {last_err}\n{logs}")


def _ensure_postgres_catalog_seeded(
    runtime_bin: str,
    container_name: str,
    pg_user: str,
    pg_db: str,
    init_sql_container_path: str = "/docker-entrypoint-initdb.d/01_init.sql",
) -> bool:
    """Seed init.sql strictly when public.catalog_nodes is absent (empty DB fallback). Returns True if seeded."""
    if not re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]*", pg_user):
        raise SystemExit(f"[!] Invalid PostgreSQL user identifier: {pg_user!r}")
    if not re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]*", pg_db):
        raise SystemExit(f"[!] Invalid PostgreSQL database identifier: {pg_db!r}")
    probe = subprocess.run(
        [
            runtime_bin, "exec", container_name, "psql",
            "-v", "ON_ERROR_STOP=1", "-U", pg_user, "-d", pg_db,
            "-tAc", "SELECT to_regclass('public.catalog_nodes') IS NOT NULL;",
        ],
        capture_output=True,
        text=True,
    )
    if probe.returncode != 0:
        err = (probe.stderr or probe.stdout or f"exit {probe.returncode}").strip()
        raise SystemExit(f"[!] Failed checking catalog_nodes existence on {container_name}: {err}")
    if probe.stdout.strip() == "t":
        return False
    print(f"  [*] Empty Postgres database detected on {container_name}; seeding {init_sql_container_path}...")
    seed = subprocess.run(
        [
            runtime_bin, "exec", container_name, "psql",
            "-v", "ON_ERROR_STOP=1", "-q", "-U", pg_user, "-d", pg_db,
            "-f", init_sql_container_path,
        ],
        capture_output=True,
        text=True,
    )
    if seed.returncode != 0:
        err = (seed.stderr or seed.stdout or f"exit {seed.returncode}").strip()
        raise SystemExit(f"[!] Failed seeding {init_sql_container_path} on {container_name}: {err}")
    print(f"  [✓] Seeded catalog schema & baseline data on {container_name}")
    return True


def build_reconcile_instance_node_sql(instance: str, port_offset: int) -> str:
    """Build idempotent SQL aligning the root kind='instance' row to (instance, port_offset)."""
    if not re.fullmatch(r"[a-z][a-z0-9_]{1,62}", instance):
        raise ValueError(f"Invalid instance identifier: {instance!r}")
    if isinstance(port_offset, bool) or not isinstance(port_offset, int) or port_offset < 0:
        raise ValueError(f"Invalid port_offset (expected non-negative int): {port_offset!r}")
    return f"""DO $$
DECLARE
    v_old_cp text;
    v_cur_inst text;
    v_cur_offset text;
    v_new_cp text := '{instance}';
    v_new_offset int := {port_offset};
BEGIN
    SELECT class_path, COALESCE(data->>'instance', ''), COALESCE(data->>'port_offset', '')
    INTO v_old_cp, v_cur_inst, v_cur_offset
    FROM public.catalog_nodes
    WHERE kind = 'instance'
    LIMIT 1;
    IF v_old_cp IS NULL THEN
        RAISE EXCEPTION '[1004] Missing kind=''instance'' root node in public.catalog_nodes.';
    END IF;
    IF v_old_cp = v_new_cp AND v_cur_inst = v_new_cp AND v_cur_offset = v_new_offset::text THEN
        RETURN;
    END IF;
    UPDATE public.catalog_nodes
    SET class_path = v_new_cp,
        node_id = 'instance_' || v_new_cp,
        title = 'FlockV Instance (' || v_new_cp || ')',
        data = COALESCE(data, '{{}}'::jsonb) || jsonb_build_object('instance', v_new_cp, 'port_offset', v_new_offset),
        updated_at = EXTRACT(EPOCH FROM clock_timestamp())
    WHERE class_path = v_old_cp AND kind = 'instance';
    IF v_old_cp <> v_new_cp THEN
        UPDATE public.catalog_edges SET target_class_path = v_new_cp WHERE target_class_path = v_old_cp;
        UPDATE public.catalog_revisions SET class_path = v_new_cp WHERE class_path = v_old_cp;
    END IF;
END
$$;
"""


def _reconcile_postgres_instance_node(
    runtime_bin: str,
    container_name: str,
    pg_user: str,
    pg_db: str,
    instance: str,
    port_offset: int,
) -> None:
    sql_stmt = build_reconcile_instance_node_sql(instance, port_offset)
    proc = subprocess.run(
        [runtime_bin, "exec", "-i", container_name, "psql", "-v", "ON_ERROR_STOP=1", "-q", "-U", pg_user, "-d", pg_db],
        input=sql_stmt,
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()
        raise SystemExit(f"[!] Failed reconciling instance node on {container_name}: {err}")


def _sync_postgres_role_password(
    runtime_bin: str,
    container_name: str,
    pg_user: str,
    pg_db: str,
    pg_pass: str,
) -> None:
    """Safely rotate the Postgres role password over local Unix socket stdin without logging secrets."""
    if not re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]*", pg_user):
        raise SystemExit(f"[!] Invalid PostgreSQL user identifier: {pg_user!r}")
    if not re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]*", pg_db):
        raise SystemExit(f"[!] Invalid PostgreSQL database identifier: {pg_db!r}")
    if not re.fullmatch(r"[0-9a-f]{32,128}", pg_pass):
        raise SystemExit("[!] POSTGRES_PASSWORD must be a CSPRNG hex token (32-128 hex chars).")
    sql_stmt = f"ALTER ROLE \"{pg_user}\" WITH PASSWORD '{pg_pass}';\n"
    proc = subprocess.run(
        [runtime_bin, "exec", "-i", container_name, "psql", "-v", "ON_ERROR_STOP=1", "-q", "-U", pg_user, "-d", pg_db],
        input=sql_stmt,
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()
        raise SystemExit(f"[!] Failed syncing Postgres role password on {container_name}: {err}")


def _wait_ekv_ready(runtime_bin: str, container_name: str, timeout_sec: float = 30.0) -> None:
    import time as _time

    deadline = _time.monotonic() + timeout_sec
    last_err = ""
    while _time.monotonic() < deadline:
        proc = subprocess.run(
            [
                runtime_bin, "exec", container_name, "sh", "-ec",
                ". /run/secrets/ekv_sovereign.env && REDISCLI_AUTH=\"$FLOCK_EKV_SOVEREIGN_PASS\" "
                "redis-cli --user \"$FLOCK_EKV_SOVEREIGN_USER\" ping"
            ],
            capture_output=True,
            text=True,
        )
        if proc.returncode == 0 and proc.stdout.strip() == "PONG":
            print(f"  [✓] EKV ready (sovereign ACL active): {container_name}")
            return
        last_err = (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()
        info = _inspect_container(runtime_bin, container_name)
        if info is not None:
            status = str((info.get("State") or {}).get("Status") or "").lower()
            if status in ("exited", "dead"):
                logs = _tail_container_logs(runtime_bin, container_name)
                raise SystemExit(f"[!] EKV container {container_name} exited prematurely ({status}).\n{logs}")
        _time.sleep(0.5)
    logs = _tail_container_logs(runtime_bin, container_name)
    raise SystemExit(f"[!] Timed out waiting for EKV {container_name} ({timeout_sec}s): {last_err}\n{logs}")


def _probe_uds_health(sock_path: str, timeout: float = 2.0) -> tuple[bool, str]:
    import json as _json
    import socket as _socket

    if not os.path.exists(sock_path):
        return False, "socket missing"
    sock = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        sock.connect(sock_path)
        req = _json.dumps({"jsonrpc": "2.0", "id": "fos_health", "action": "health", "params": {}, "meta": {}}) + "\n"
        sock.sendall(req.encode("utf-8"))
        buf = b""
        while b"\n" not in buf:
            chunk = sock.recv(4096)
            if not chunk:
                break
            buf += chunk
        if not buf:
            return False, "empty health response"
        line = buf.split(b"\n", 1)[0].decode("utf-8", errors="replace").strip()
        payload = _json.loads(line)
        if not isinstance(payload, dict):
            return False, f"unexpected health payload: {payload!r}"
        if payload.get("error"):
            return False, f"health rpc error: {payload['error']}"
        res = payload.get("result") if isinstance(payload.get("result"), dict) else payload
        if isinstance(res, dict) and res.get("status") == "healthy":
            return True, "healthy"
        return False, f"unhealthy payload: {payload}"
    except OSError as exc:
        return False, str(exc)
    except Exception as exc:
        return False, str(exc)
    finally:
        sock.close()


def _wait_uds_health_with_self_heal(
    runtime_bin: str,
    slug: str,
    container_name: str,
    ipc_probe_dir: str,
    *,
    was_already_running: bool,
    grace_sec: float = 4.0,
    timeout_sec: float = 45.0,
) -> None:
    import time as _time

    sock_path = os.path.join(ipc_probe_dir, f"{slug}.sock")

    def _poll(max_wait: float) -> tuple[bool, str]:
        deadline = _time.monotonic() + max_wait
        last_reason = "not probed"
        while _time.monotonic() < deadline:
            ok, reason = _probe_uds_health(sock_path, timeout=2.0)
            if ok:
                return True, "healthy"
            last_reason = reason
            info = _inspect_container(runtime_bin, container_name)
            if info is not None:
                status = str((info.get("State") or {}).get("Status") or "").lower()
                if status in ("exited", "dead"):
                    logs = _tail_container_logs(runtime_bin, container_name)
                    raise SystemExit(
                        f"[!] Substrate {container_name} exited prematurely ({status}).\n{logs}"
                    )
            _time.sleep(0.5)
        return False, last_reason

    initial_wait = grace_sec if was_already_running else timeout_sec
    ok, reason = _poll(initial_wait)
    if ok:
        print(f"  [✓] Substrate healthy: {slug} ({sock_path})")
        return

    if was_already_running:
        print(f"  [!] Zombie substrate detected on {container_name} ({reason}); clearing stale socket and restarting...")
        try:
            os.unlink(sock_path)
        except FileNotFoundError:
            pass
        subprocess.run([runtime_bin, "restart", container_name], check=True)
        ok, reason = _poll(timeout_sec)
        if ok:
            print(f"  [✓] Substrate recovered and healthy: {slug} ({sock_path})")
            return

    logs = _tail_container_logs(runtime_bin, container_name)
    raise SystemExit(
        f"[!] Substrate {container_name} failed UDS health check at {sock_path} ({reason}).\n{logs}"
    )


def _group_tier_waves(autostart_manifests: list[dict]) -> list[list[dict]]:
    tiers = sorted({int(m.get("tier", 3)) for m in autostart_manifests})
    waves: list[list[dict]] = []
    for t in tiers:
        tier_items = [m for m in autostart_manifests if int(m.get("tier", 3)) == t]
        if t == 2:
            id_items = [m for m in tier_items if m.get("_slug") == "identity"]
            other_items = [m for m in tier_items if m.get("_slug") != "identity"]
            if id_items:
                waves.append(id_items)
            if other_items:
                waves.append(other_items)
        else:
            waves.append(tier_items)
    return waves


def _resolve_runtime_root(base_dir: Path | None = None) -> Path:
    """Resolve writable repo root for secret/dir setup (supporting Flatcar /flockvos, dev container, and pytest tmp_path)."""
    if base_dir is not None:
        return base_dir
    if Path("/flockvos").exists():
        return CONTAINER_ROOT
    host_p = Path(HOST_ROOT)
    if (host_p / "substrate").exists():
        return host_p
    return CONTAINER_ROOT


def _parse_env_file(path: Path) -> dict[str, str]:
    parsed: dict[str, str] = {}
    if not path.is_file():
        return parsed
    for line in path.read_text(encoding="utf-8").splitlines():
        s = line.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        k, v = s.split("=", 1)
        parsed[k.strip()] = v.strip().strip('"').strip("'")
    return parsed


def _write_env_file_atomic(target: Path, kv: dict[str, str], header: str = "") -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    lines = [header.rstrip()] if header else []
    for k, v in kv.items():
        lines.append(f"{k}={v}")
    payload = ("\n".join(lines) + "\n").encode("utf-8")
    fd = os.open(str(target), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        os.write(fd, payload)
    finally:
        os.close(fd)
    os.chmod(target, 0o600)


def _rewrite_env_file_atomic(target: Path, kv: dict[str, str], header: str = "") -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target.with_name(f".{target.name}.tmp.{os.getpid()}")
    lines = [header.rstrip()] if header else []
    for k, v in kv.items():
        lines.append(f"{k}={v}")
    payload = ("\n".join(lines) + "\n").encode("utf-8")
    fd = os.open(str(tmp_path), os.O_CREAT | os.O_TRUNC | os.O_WRONLY, 0o600)
    try:
        os.write(fd, payload)
    finally:
        os.close(fd)
    os.chmod(tmp_path, 0o600)
    os.replace(tmp_path, target)
    os.chmod(target, 0o600)


def ensure_postgres_secret(base_dir: Path | None = None) -> tuple[Path, dict[str, str]]:
    """Ensure secrets/postgres.env exists (0600) with CSPRNG POSTGRES_PASSWORD."""
    root = _resolve_runtime_root(base_dir)
    secrets_dir = root / "secrets"
    secrets_dir.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(secrets_dir, 0o700)
    except OSError:
        pass
    target = secrets_dir / "postgres.env"
    if target.is_dir():
        raise SystemExit(f"[!] Invalid postgres.env path is a directory: {target}")
    if target.is_file():
        vals = _parse_env_file(target)
        if vals.get("POSTGRES_USER") and vals.get("POSTGRES_DB") and vals.get("POSTGRES_PASSWORD"):
            try:
                os.chmod(target, 0o600)
            except OSError:
                pass
            return target, vals
    vals = {
        "POSTGRES_USER": "flock",
        "POSTGRES_DB": "flock",
        "POSTGRES_PASSWORD": _secrets_mod.token_hex(32),
    }
    try:
        _write_env_file_atomic(target, vals, "# Auto-generated PostgreSQL sovereign credentials (mode 0600)")
        print(f"  [+] Generated postgres secret ({target}, mode 0600)")
    except FileExistsError:
        vals = _parse_env_file(target)
    return target, vals


def ensure_postgres_runtime_secret(base_dir: Path | None = None) -> tuple[Path, dict[str, str]]:
    """
    Ensure secrets/postgres_runtime.env exists (0600) with least-privilege
    `flock_app` and `flock_pack_installer` CSPRNG credentials (never storing `flock` owner creds).
    """
    root = _resolve_runtime_root(base_dir)
    secrets_dir = root / "secrets"
    secrets_dir.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(secrets_dir, 0o700)
    except OSError:
        pass
    target = secrets_dir / "postgres_runtime.env"
    if target.is_dir():
        raise SystemExit(f"[!] Invalid postgres_runtime.env path is a directory: {target}")
    existing = _parse_env_file(target) if target.is_file() else {}
    vals = {
        "POSTGRES_DB": existing.get("POSTGRES_DB") or "flock",
        "FLOCK_DB_APP_USER": existing.get("FLOCK_DB_APP_USER") or "flock_app",
        "FLOCK_DB_APP_PASSWORD": existing.get("FLOCK_DB_APP_PASSWORD") or _secrets_mod.token_hex(32),
        "FLOCK_DB_PACK_INSTALLER_USER": existing.get("FLOCK_DB_PACK_INSTALLER_USER") or "flock_pack_installer",
        "FLOCK_DB_PACK_INSTALLER_PASSWORD": existing.get("FLOCK_DB_PACK_INSTALLER_PASSWORD") or _secrets_mod.token_hex(32),
    }
    needed_rewrite = (
        not target.is_file()
        or "POSTGRES_USER" in existing
        or "POSTGRES_PASSWORD" in existing
        or any(existing.get(k) != v for k, v in vals.items())
    )
    if needed_rewrite:
        _rewrite_env_file_atomic(
            target,
            vals,
            "# Auto-generated least-privilege PostgreSQL runtime credentials (mode 0600)",
        )
        print(f"  [+] Provisioned postgres_runtime.env ({target}, mode 0600)")
    else:
        try:
            os.chmod(target, 0o600)
        except OSError:
            pass
    return target, vals


def ensure_pack_ipc_token_secret(base_dir: Path | None = None) -> tuple[Path, dict[str, str]]:
    """Ensure secrets/pack_ipc_token.env exists (0600) for workflow <-> database pack UDS authorization."""
    root = _resolve_runtime_root(base_dir)
    secrets_dir = root / "secrets"
    secrets_dir.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(secrets_dir, 0o700)
    except OSError:
        pass
    target = secrets_dir / "pack_ipc_token.env"
    if target.is_dir():
        raise SystemExit(f"[!] Invalid pack_ipc_token.env path is a directory: {target}")
    existing = _parse_env_file(target) if target.is_file() else {}
    tok = existing.get("FLOCK_PACK_IPC_TOKEN") or ""
    if re.fullmatch(r"[0-9a-f]{32,128}", tok):
        try:
            os.chmod(target, 0o600)
        except OSError:
            pass
        return target, {"FLOCK_PACK_IPC_TOKEN": tok}
    vals = {"FLOCK_PACK_IPC_TOKEN": _secrets_mod.token_hex(32)}
    _rewrite_env_file_atomic(
        target,
        vals,
        "# Auto-generated internal pack UDS authorization token (mode 0600)",
    )
    print(f"  [+] Provisioned pack_ipc_token.env ({target}, mode 0600)")
    return target, vals


def build_postgres_roles_and_grants_sql(
    pg_db: str,
    app_user: str,
    app_pass: str,
    installer_user: str,
    installer_pass: str,
) -> str:
    """
    Build a deterministic, transactional SQL script provisioning `flock_app` and
    `flock_pack_installer`, least-privilege table/sequence/function grants, and FORCE RLS
    policies on `public.catalog_nodes` and `public.catalog_edges`.
    """
    for ident_label, ident in (
        ("pg_db", pg_db),
        ("app_user", app_user),
        ("installer_user", installer_user),
    ):
        if not re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]*", ident):
            raise ValueError(f"Invalid PostgreSQL identifier for {ident_label}: {ident!r}")
    if app_user == installer_user or app_user in ("flock", "postgres", "PUBLIC") or installer_user in ("flock", "postgres", "PUBLIC"):
        raise ValueError("Runtime role names must be distinct non-owner roles.")
    for pw_label, pw in (("app_pass", app_pass), ("installer_pass", installer_pass)):
        if not re.fullmatch(r"[0-9a-f]{32,128}", pw):
            raise ValueError(f"{pw_label} must be 32-128 hex chars.")

    return f"""BEGIN;

DO $flock_roles_auth$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{app_user}') THEN
        CREATE ROLE "{app_user}" WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD '{app_pass}';
    ELSE
        ALTER ROLE "{app_user}" WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD '{app_pass}';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{installer_user}') THEN
        CREATE ROLE "{installer_user}" WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD '{installer_pass}';
    ELSE
        ALTER ROLE "{installer_user}" WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD '{installer_pass}';
    END IF;
END
$flock_roles_auth$;

REVOKE CREATE ON SCHEMA public FROM PUBLIC;
REVOKE ALL ON SCHEMA public FROM PUBLIC;
REVOKE ALL ON DATABASE "{pg_db}" FROM PUBLIC;
REVOKE ALL ON ALL TABLES IN SCHEMA public FROM PUBLIC;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM PUBLIC;

GRANT CONNECT, TEMP ON DATABASE "{pg_db}" TO "{app_user}";
GRANT USAGE ON SCHEMA public TO "{app_user}";

GRANT CONNECT ON DATABASE "{pg_db}" TO "{installer_user}";
GRANT USAGE ON SCHEMA public TO "{installer_user}";

DO $flock_privs$
DECLARE
    v_rec record;
    v_tbl text;
    v_fn text;
    v_priv_fns text[] := ARRAY[
        'fn_package_import_sealed_pack',
        'fn_package_uninstall_pack',
        'fn_migrate_profiles_to_engines',
        'fn_migrate_modes_v2',
        'fn_migrate_room_memberships',
        'fn_migrate_legislation_backfill_modes',
        'fn_migrate_legislation_b7b_modes',
        'fn_migrate_web_search_settings',
        'fn_migrate_retire_nostr',
        'fn_migrate_relocate_7dtd_skill'
    ];
    v_inst_rw_tables text[] := ARRAY[
        'catalog_nodes',
        'catalog_edges',
        'catalog_revisions',
        'mode_overrides',
        'pack_installs',
        'pack_ui_assets',
        'pack_licenses'
    ];
    v_inst_fns text[] := ARRAY[
        'public.fn_package_import_sealed_pack(jsonb, jsonb, double precision, jsonb)',
        'public.fn_package_uninstall_pack(text, text)',
        'public.fn_is_sealed_node(text)',
        'public.fn_is_installed_pack_node(text, text)',
        'public.fn_catalog_nodes_before()',
        'public.sync_catalog_edges_fn()',
        'public.fn_catalog_setting_contract()',
        'public.fn_setting_value_error(jsonb)'
    ];
BEGIN
    FOR v_rec IN
        SELECT c.relkind, c.relname
        FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'public'
          AND c.relkind IN ('r', 'p', 'v', 'm', 'S')
    LOOP
        EXECUTE format(
            'REVOKE ALL ON %s public.%I FROM %I, %I',
            CASE WHEN v_rec.relkind = 'S' THEN 'SEQUENCE' ELSE 'TABLE' END,
            v_rec.relname,
            '{app_user}',
            '{installer_user}'
        );

        IF v_rec.relkind IN ('r', 'p') THEN
            IF v_rec.relname = 'pack_installs' THEN
                EXECUTE format('GRANT SELECT ON TABLE public.%I TO %I', v_rec.relname, '{app_user}');
            ELSE
                EXECUTE format('GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.%I TO %I', v_rec.relname, '{app_user}');
            END IF;
        ELSIF v_rec.relkind IN ('v', 'm') THEN
            EXECUTE format('GRANT SELECT ON TABLE public.%I TO %I', v_rec.relname, '{app_user}');
        ELSIF v_rec.relkind = 'S' THEN
            EXECUTE format('GRANT USAGE, SELECT ON SEQUENCE public.%I TO %I', v_rec.relname, '{app_user}');
        END IF;
    END LOOP;

    FOR v_rec IN
        SELECT p.proname, pg_get_function_identity_arguments(p.oid) AS id_args
        FROM pg_proc p
        JOIN pg_namespace n ON n.oid = p.pronamespace
        WHERE n.nspname = 'public'
          AND p.prokind IN ('f', 'p')
          AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.objid = p.oid AND d.deptype = 'e')
    LOOP
        EXECUTE format('REVOKE ALL ON FUNCTION public.%I(%s) FROM PUBLIC', v_rec.proname, v_rec.id_args);
        EXECUTE format('REVOKE ALL ON FUNCTION public.%I(%s) FROM %I, %I', v_rec.proname, v_rec.id_args, '{app_user}', '{installer_user}');
        IF NOT (v_rec.proname = ANY(v_priv_fns)) THEN
            EXECUTE format('GRANT EXECUTE ON FUNCTION public.%I(%s) TO %I', v_rec.proname, v_rec.id_args, '{app_user}');
        END IF;
    END LOOP;

    FOREACH v_tbl IN ARRAY v_inst_rw_tables LOOP
        IF to_regclass('public.' || v_tbl) IS NOT NULL THEN
            EXECUTE format('GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.%I TO %I', v_tbl, '{installer_user}');
        END IF;
    END LOOP;
    IF to_regclass('public.audit_ledger') IS NOT NULL THEN
        EXECUTE format('GRANT SELECT, INSERT ON TABLE public.audit_ledger TO %I', '{installer_user}');
    END IF;
    IF to_regclass('public.data_records') IS NOT NULL THEN
        EXECUTE format('GRANT SELECT, DELETE ON TABLE public.data_records TO %I', '{installer_user}');
    END IF;
    IF to_regclass('public.catalog_edges_edge_id_seq') IS NOT NULL THEN
        EXECUTE format('GRANT USAGE, SELECT ON SEQUENCE public.catalog_edges_edge_id_seq TO %I', '{installer_user}');
    END IF;
    IF to_regclass('public.catalog_revisions_revision_id_seq') IS NOT NULL THEN
        EXECUTE format('GRANT USAGE, SELECT ON SEQUENCE public.catalog_revisions_revision_id_seq TO %I', '{installer_user}');
    END IF;
    FOREACH v_fn IN ARRAY v_inst_fns LOOP
        IF to_regprocedure(v_fn) IS NOT NULL THEN
            EXECUTE format('GRANT EXECUTE ON FUNCTION %s TO %I', v_fn, '{installer_user}');
        END IF;
    END LOOP;
END
$flock_privs$;

DO $flock_rls$
BEGIN
    IF to_regclass('public.catalog_nodes') IS NOT NULL AND to_regprocedure('public.fn_is_sealed_node(text)') IS NOT NULL THEN
        ALTER TABLE public.catalog_nodes ENABLE ROW LEVEL SECURITY;
        ALTER TABLE public.catalog_nodes FORCE ROW LEVEL SECURITY;

        DROP POLICY IF EXISTS flock_app_select ON public.catalog_nodes;
        CREATE POLICY flock_app_select ON public.catalog_nodes
            FOR SELECT TO "{app_user}" USING (true);

        DROP POLICY IF EXISTS flock_app_insert ON public.catalog_nodes;
        CREATE POLICY flock_app_insert ON public.catalog_nodes
            FOR INSERT TO "{app_user}"
            WITH CHECK (pack_seal IS NULL AND NOT public.fn_is_sealed_node(class_path));

        DROP POLICY IF EXISTS flock_app_update ON public.catalog_nodes;
        CREATE POLICY flock_app_update ON public.catalog_nodes
            FOR UPDATE TO "{app_user}"
            USING (pack_seal IS NULL AND NOT public.fn_is_sealed_node(class_path))
            WITH CHECK (pack_seal IS NULL AND NOT public.fn_is_sealed_node(class_path));

        DROP POLICY IF EXISTS flock_app_delete ON public.catalog_nodes;
        CREATE POLICY flock_app_delete ON public.catalog_nodes
            FOR DELETE TO "{app_user}"
            USING (pack_seal IS NULL AND NOT public.fn_is_sealed_node(class_path));

        DROP POLICY IF EXISTS flock_pack_installer_all ON public.catalog_nodes;
        CREATE POLICY flock_pack_installer_all ON public.catalog_nodes
            FOR ALL TO "{installer_user}" USING (true) WITH CHECK (true);
    END IF;

    IF to_regclass('public.pack_ui_assets') IS NOT NULL THEN
        ALTER TABLE public.pack_ui_assets ENABLE ROW LEVEL SECURITY;
        ALTER TABLE public.pack_ui_assets FORCE ROW LEVEL SECURITY;

        DROP POLICY IF EXISTS flock_app_pack_ui_assets_select ON public.pack_ui_assets;
        CREATE POLICY flock_app_pack_ui_assets_select ON public.pack_ui_assets
            FOR SELECT TO "{app_user}" USING (true);

        DROP POLICY IF EXISTS flock_app_pack_ui_assets_insert ON public.pack_ui_assets;
        CREATE POLICY flock_app_pack_ui_assets_insert ON public.pack_ui_assets
            FOR INSERT TO "{app_user}"
            WITH CHECK (
                NOT is_sealed
                AND NOT EXISTS (SELECT 1 FROM public.pack_installs pi WHERE pi.pack_id = pack_ui_assets.pack_id)
                AND domain <> ALL(ARRAY['cognition','database','docs','ekv','http','hypervisor','identity','inference','room','sdlc','system','tracker','web','workflow']::text[])
            );

        DROP POLICY IF EXISTS flock_app_pack_ui_assets_update ON public.pack_ui_assets;
        CREATE POLICY flock_app_pack_ui_assets_update ON public.pack_ui_assets
            FOR UPDATE TO "{app_user}"
            USING (
                NOT is_sealed
                AND NOT EXISTS (SELECT 1 FROM public.pack_installs pi WHERE pi.pack_id = pack_ui_assets.pack_id)
                AND domain <> ALL(ARRAY['cognition','database','docs','ekv','http','hypervisor','identity','inference','room','sdlc','system','tracker','web','workflow']::text[])
            )
            WITH CHECK (
                NOT is_sealed
                AND NOT EXISTS (SELECT 1 FROM public.pack_installs pi WHERE pi.pack_id = pack_ui_assets.pack_id)
                AND domain <> ALL(ARRAY['cognition','database','docs','ekv','http','hypervisor','identity','inference','room','sdlc','system','tracker','web','workflow']::text[])
            );

        DROP POLICY IF EXISTS flock_app_pack_ui_assets_delete ON public.pack_ui_assets;
        CREATE POLICY flock_app_pack_ui_assets_delete ON public.pack_ui_assets
            FOR DELETE TO "{app_user}"
            USING (
                NOT is_sealed
                AND NOT EXISTS (SELECT 1 FROM public.pack_installs pi WHERE pi.pack_id = pack_ui_assets.pack_id)
                AND domain <> ALL(ARRAY['cognition','database','docs','ekv','http','hypervisor','identity','inference','room','sdlc','system','tracker','web','workflow']::text[])
            );

        DROP POLICY IF EXISTS flock_pack_installer_pack_ui_assets_all ON public.pack_ui_assets;
        CREATE POLICY flock_pack_installer_pack_ui_assets_all ON public.pack_ui_assets
            FOR ALL TO "{installer_user}" USING (true) WITH CHECK (true);
    END IF;

    IF to_regclass('public.catalog_edges') IS NOT NULL AND to_regprocedure('public.fn_is_sealed_node(text)') IS NOT NULL THEN
        ALTER TABLE public.catalog_edges ENABLE ROW LEVEL SECURITY;
        ALTER TABLE public.catalog_edges FORCE ROW LEVEL SECURITY;

        DROP POLICY IF EXISTS flock_app_edges_select ON public.catalog_edges;
        CREATE POLICY flock_app_edges_select ON public.catalog_edges
            FOR SELECT TO "{app_user}" USING (true);

        DROP POLICY IF EXISTS flock_app_edges_insert ON public.catalog_edges;
        CREATE POLICY flock_app_edges_insert ON public.catalog_edges
            FOR INSERT TO "{app_user}"
            WITH CHECK (NOT public.fn_is_sealed_node(source_class_path));

        DROP POLICY IF EXISTS flock_app_edges_update ON public.catalog_edges;
        CREATE POLICY flock_app_edges_update ON public.catalog_edges
            FOR UPDATE TO "{app_user}"
            USING (NOT public.fn_is_sealed_node(source_class_path))
            WITH CHECK (NOT public.fn_is_sealed_node(source_class_path));

        DROP POLICY IF EXISTS flock_app_edges_delete ON public.catalog_edges;
        CREATE POLICY flock_app_edges_delete ON public.catalog_edges
            FOR DELETE TO "{app_user}"
            USING (NOT public.fn_is_sealed_node(source_class_path));

        DROP POLICY IF EXISTS flock_pack_installer_edges_all ON public.catalog_edges;
        CREATE POLICY flock_pack_installer_edges_all ON public.catalog_edges
            FOR ALL TO "{installer_user}" USING (true) WITH CHECK (true);
    END IF;
END
$flock_rls$;

COMMIT;
"""


def _sync_postgres_roles_and_grants(
    runtime_bin: str,
    container_name: str,
    pg_vals: dict[str, str],
    rt_vals: dict[str, str],
) -> None:
    """Provision least-privilege runtime roles, grants, and FORCE RLS via owner Unix-socket psql."""
    sql_stmt = build_postgres_roles_and_grants_sql(
        pg_vals["POSTGRES_DB"],
        rt_vals["FLOCK_DB_APP_USER"],
        rt_vals["FLOCK_DB_APP_PASSWORD"],
        rt_vals["FLOCK_DB_PACK_INSTALLER_USER"],
        rt_vals["FLOCK_DB_PACK_INSTALLER_PASSWORD"],
    )
    proc = subprocess.run(
        [
            runtime_bin,
            "exec",
            "-i",
            container_name,
            "psql",
            "-v",
            "ON_ERROR_STOP=1",
            "-q",
            "-U",
            pg_vals["POSTGRES_USER"],
            "-d",
            pg_vals["POSTGRES_DB"],
        ],
        input=sql_stmt,
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()
        raise SystemExit(f"[!] Failed syncing Postgres runtime roles/grants on {container_name}: {err}")


def ensure_ekv_sovereign_secret(base_dir: Path | None = None) -> tuple[Path, dict[str, str]]:
    """Ensure secrets/ekv_sovereign.env exists (0600) with CSPRNG sovereign Redis ACL password."""
    root = _resolve_runtime_root(base_dir)
    secrets_dir = root / "secrets"
    secrets_dir.mkdir(parents=True, exist_ok=True)
    target = secrets_dir / "ekv_sovereign.env"
    if target.is_dir():
        raise SystemExit(f"[!] Invalid ekv_sovereign.env path is a directory: {target}")
    if target.is_file():
        vals = _parse_env_file(target)
        if vals.get("FLOCK_EKV_SOVEREIGN_USER") and vals.get("FLOCK_EKV_SOVEREIGN_PASS"):
            try:
                os.chmod(target, 0o600)
            except OSError:
                pass
            return target, vals
    vals = {
        "FLOCK_EKV_SOVEREIGN_USER": "sovereign",
        "FLOCK_EKV_SOVEREIGN_PASS": _secrets_mod.token_hex(32),
    }
    try:
        _write_env_file_atomic(target, vals, "# Auto-generated EKV sovereign ACL credentials (mode 0600)")
        print(f"  [+] Generated EKV sovereign secret ({target}, mode 0600)")
    except FileExistsError:
        vals = _parse_env_file(target)
    return target, vals


def ensure_inbound_secret_file(base_dir: Path | None = None) -> Path:
    """Ensure dedicated secrets/inbound.env vault exists (0600) for inbound header_secret webhooks."""
    root = _resolve_runtime_root(base_dir)
    secrets_dir = root / "secrets"
    secrets_dir.mkdir(parents=True, exist_ok=True)
    target = secrets_dir / "inbound.env"
    if target.is_dir():
        raise SystemExit(f"[!] Invalid inbound.env path is a directory: {target}")
    if not target.is_file():
        try:
            _write_env_file_atomic(
                target,
                {},
                "# Dedicated inbound header_secret webhook vault (mode 0600, keys: FLOCK_INBOUND_SECRET_<KEY>)",
            )
            print(f"  [+] Initialized inbound webhook secret vault ({target}, mode 0600)")
        except FileExistsError:
            pass
    else:
        try:
            os.chmod(target, 0o600)
        except OSError:
            pass
    return target


def ensure_pack_publishers_secret(base_dir: Path | None = None) -> Path:
    """Ensure dedicated secrets/pack_publishers.json trust store exists (0600, empty by default)."""
    root = _resolve_runtime_root(base_dir)
    secrets_dir = root / "secrets"
    secrets_dir.mkdir(parents=True, exist_ok=True)
    target = secrets_dir / "pack_publishers.json"
    if target.is_dir():
        raise SystemExit(f"[!] Invalid pack_publishers.json path is a directory: {target}")
    if not target.is_file():
        try:
            fd = os.open(str(target), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            try:
                os.write(fd, b'{"publishers": []}\n')
            finally:
                os.close(fd)
            os.chmod(target, 0o600)
            print(f"  [+] Initialized empty pack publishers trust store ({target}, mode 0600)")
        except FileExistsError:
            pass
    else:
        try:
            os.chmod(target, 0o600)
        except OSError:
            pass
    return target


def ensure_instance_id_secret(base_dir: Path | None = None) -> Path:
    """Ensure persistent node instance_id ('flk_inst_<24-hex>') exists at secrets/instance_id (0600)."""
    import re as _re

    root = _resolve_runtime_root(base_dir)
    secrets_dir = root / "secrets"
    secrets_dir.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(secrets_dir, 0o700)
    except OSError:
        pass
    target = secrets_dir / "instance_id"
    if target.is_dir():
        raise SystemExit(f"[!] Invalid instance_id path is a directory: {target}")
    pat = _re.compile(r"^flk_inst_[0-9a-f]{24}$")
    if target.is_file():
        existing = target.read_text(encoding="utf-8").strip()
        if existing:
            if not pat.fullmatch(existing):
                raise SystemExit(
                    f"[!] Invalid existing instance_id in {target} (expected flk_inst_<24-hex>)."
                )
            try:
                os.chmod(target, 0o600)
            except OSError:
                pass
            return target
    inst_val = f"flk_inst_{_secrets_mod.token_hex(12)}"
    tmp_path = secrets_dir / f".instance_id.tmp.{os.getpid()}"
    try:
        fd = os.open(str(tmp_path), os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
        try:
            os.write(fd, (inst_val + "\n").encode("ascii"))
        finally:
            os.close(fd)
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, target)
        os.chmod(target, 0o600)
        print(f"  [+] Generated persistent node instance_id ({target}, mode 0600)")
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
    return target


def ensure_oidc_signing_key_secret(base_dir: Path | None = None) -> Path:
    """Ensure secrets/oidc_signing_key.der exists (0600) with a PKCS#8 DER ML-DSA-87 session keypair."""
    root = _resolve_runtime_root(base_dir)
    secrets_dir = root / "secrets"
    secrets_dir.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(secrets_dir, 0o700)
    except OSError:
        pass
    target = secrets_dir / "oidc_signing_key.der"
    if target.is_dir():
        raise SystemExit(f"[!] Invalid oidc_signing_key.der path is a directory: {target}")
    if target.is_file() and target.stat().st_size > 0:
        try:
            os.chmod(target, 0o600)
        except OSError:
            pass
        return target

    from sdk.crypto_pqc import get_default_provider

    priv_der, _ = get_default_provider().generate_signing_keypair()
    tmp_path = secrets_dir / f".oidc_signing_key.der.tmp.{os.getpid()}"
    try:
        fd = os.open(str(tmp_path), os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
        try:
            os.write(fd, priv_der)
        finally:
            os.close(fd)
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, target)
        os.chmod(target, 0o600)
        print(f"  [+] Generated ML-DSA-87 OIDC session signing key ({target}, mode 0600)")
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
    return target


def ensure_gateway_secrets(
    base_dir: Path | None = None,
    workers: tuple[tuple[str, bool], ...] = (
        ("rooms", True),
        ("legislation", False),
        ("news", False),
        ("household", False),
    ),
) -> dict[str, Path]:
    """Ensure per-worker secrets/gateways/gw_<slug>.env files exist (0700 dir, 0600 files)."""
    root = _resolve_runtime_root(base_dir)
    gw_dir = root / "secrets" / "gateways"
    gw_dir.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(gw_dir.parent, 0o700)
        os.chmod(gw_dir, 0o700)
    except OSError:
        pass
    out: dict[str, Path] = {}
    for slug, enable_ws in workers:
        target = gw_dir / f"gw_{slug}.env"
        if target.is_dir():
            raise SystemExit(f"[!] Invalid gateway secret path is a directory: {target}")
        vals = _parse_env_file(target) if target.is_file() else {}
        changed = not target.is_file()
        if not vals.get("FLOCK_GW_EKV_USER"):
            vals["FLOCK_GW_EKV_USER"] = f"gw_{slug}"
            changed = True
        if not vals.get("FLOCK_GW_EKV_PASS"):
            vals["FLOCK_GW_EKV_PASS"] = _secrets_mod.token_hex(32)
            changed = True
        if enable_ws:
            if not vals.get("FLOCK_GW_WS_USER"):
                vals["FLOCK_GW_WS_USER"] = f"gw_{slug}_ws"
                changed = True
            if not vals.get("FLOCK_GW_WS_PASS"):
                vals["FLOCK_GW_WS_PASS"] = _secrets_mod.token_hex(32)
                changed = True
        if changed:
            _rewrite_env_file_atomic(
                target,
                vals,
                f"# Per-worker Redis ACL credentials for gateway '{slug}' (mode 0600)",
            )
            print(f"  [+] Provisioned per-worker gateway secret ({target}, mode 0600)")
        else:
            try:
                os.chmod(target, 0o600)
            except OSError:
                pass
        out[slug] = target
    return out


def _ensure_container_network_attached(
    runtime_bin: str,
    net_name: str,
    container_name: str,
    *,
    aliases: tuple[str, ...] = (),
) -> None:
    """Attach an existing container to a secondary Docker network idempotently."""
    info = _inspect_container(runtime_bin, container_name)
    if isinstance(info, dict):
        nets = (info.get("NetworkSettings") or {}).get("Networks") or {}
        if net_name in nets:
            return
    cmd = [runtime_bin, "network", "connect"]
    for alias in aliases:
        cmd.extend(["--alias", alias])
    cmd.extend([net_name, container_name])
    subprocess.run(cmd, capture_output=True, text=True, check=True)


def _ensure_node_nsec_secret() -> Path:
    """Ensure secrets/node_nsec exists with 0600 CSPRNG 32-byte hex (refusing directories)."""
    root = _resolve_runtime_root()
    candidates = [root / "secrets" / "node_nsec"]
    host_secrets = Path(HOST_ROOT) / "secrets" / "node_nsec"
    if host_secrets != candidates[0]:
        candidates.append(host_secrets)

    for cand in candidates:
        if cand.is_dir():
            raise SystemExit(
                f"[!] Invalid node_nsec path is a directory instead of a file: {cand}. "
                "Remove the directory and re-run ./fos up."
            )
        if cand.is_file():
            raw = cand.read_text(encoding="utf-8").strip()
            if raw:
                try:
                    os.chmod(cand, 0o600)
                except OSError:
                    pass
                return cand

    target = candidates[0]
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(target), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        try:
            os.write(fd, (_secrets_mod.token_hex(32) + "\n").encode("ascii"))
        finally:
            os.close(fd)
        os.chmod(target, 0o600)
        print(f"  [+] Generated node_nsec secret ({target}, mode 0600)")
        return target
    except FileExistsError:
        return target
    except OSError as exc:
        raise SystemExit(
            f"[!] Unable to initialize required node_nsec secret at {target}: {exc}"
        ) from exc


def cmd_up(runtime_bin: str, manifests: list[dict], *, recreate: bool = False):
    print(f"[*] Booting FlockV OS via {runtime_bin} [Instance: {INSTANCE}]")
    root = _resolve_runtime_root()
    for d in (
        root / "data" / "postgres",
        root / "data" / "database",
        root / "data" / "rooms",
        root / "data" / "gameserver",
        root / "data" / "caddy" / "data",
        root / "data" / "caddy" / "config",
        root / "packs",
    ):
        d.mkdir(parents=True, exist_ok=True)
    _ensure_node_nsec_secret()
    _, pg_vals = ensure_postgres_secret(root)
    _, rt_vals = ensure_postgres_runtime_secret(root)
    ensure_pack_ipc_token_secret(root)
    ensure_oidc_signing_key_secret(root)
    ensure_instance_id_secret(root)
    ensure_ekv_sovereign_secret(root)
    ensure_inbound_secret_file(root)
    ensure_pack_publishers_secret(root)
    ensure_gateway_secrets(root)

    net_name = f"{INSTANCE}_net"
    dmz_net_name = f"{INSTANCE}_dmz_net"
    egress_net_name = f"{INSTANCE}_egress_net"
    for n in (net_name, dmz_net_name, egress_net_name):
        subprocess.run([runtime_bin, "network", "create", n], capture_output=True)

    ipc_probe_dir = _resolve_ipc_probe_dir()
    autostart_manifests = [m for m in manifests if m.get("autostart", True)]
    for wave in _group_tier_waves(autostart_manifests):
        launched: list[tuple[dict, str, bool]] = []
        for m in wave:
            c_name, was_running = _ensure_tier_container(
                runtime_bin,
                net_name,
                m,
                recreate=recreate,
                ipc_probe_dir=ipc_probe_dir,
            )
            launched.append((m, c_name, was_running))

        for m, c_name, was_running in launched:
            slug = m["_slug"]
            runtime = m.get("runtime", {})
            if slug == "postgres":
                _wait_postgres_ready(runtime_bin, c_name)
                _ensure_postgres_catalog_seeded(
                    runtime_bin,
                    c_name,
                    pg_vals["POSTGRES_USER"],
                    pg_vals["POSTGRES_DB"],
                )
                _sync_postgres_role_password(
                    runtime_bin,
                    c_name,
                    pg_vals["POSTGRES_USER"],
                    pg_vals["POSTGRES_DB"],
                    pg_vals["POSTGRES_PASSWORD"],
                )
                _sync_postgres_roles_and_grants(
                    runtime_bin,
                    c_name,
                    pg_vals,
                    rt_vals,
                )
                _reconcile_postgres_instance_node(
                    runtime_bin,
                    c_name,
                    pg_vals["POSTGRES_USER"],
                    pg_vals["POSTGRES_DB"],
                    INSTANCE,
                    PORT_OFFSET,
                )
            elif slug == "ekv":
                _wait_ekv_ready(runtime_bin, c_name)
                _ensure_container_network_attached(
                    runtime_bin,
                    dmz_net_name,
                    c_name,
                    aliases=("ekv", f"{INSTANCE}_ekv"),
                )
            elif "command" not in runtime:
                _wait_uds_health_with_self_heal(
                    runtime_bin,
                    slug,
                    c_name,
                    ipc_probe_dir,
                    was_already_running=was_running,
                )
                if slug == "workflow":
                    _ensure_container_network_attached(runtime_bin, egress_net_name, c_name)

    print("[✓] All manifest-declared substrates successfully launched.")


def cmd_down(runtime_bin: str, manifests: list[dict]):
    print(f"[*] Tearing down FlockV OS [Instance: {INSTANCE}]...")
    for m in reversed(manifests):
        container_name = f"{INSTANCE}_{m['_slug']}"
        subprocess.run([runtime_bin, "rm", "-f", container_name], capture_output=True)
        print(f"  [-] Stopped {container_name}")
    print("[✓] Stack stopped.")


def cmd_auth(argv: list[str]) -> None:
    """Host-CLI authentication break-glass emergency utilities (never exposed over HTTP)."""
    import argparse as _argparse
    import asyncio as _asyncio
    import datetime as _dt
    from sdk.ipc.client import UdsClient

    parser = _argparse.ArgumentParser(prog="fos auth")
    sub = parser.add_subparsers(dest="subcommand", required=True)
    bg = sub.add_parser(
        "break-glass",
        help="Mint a single-use, time-bounded (<=900s) ML-DSA-87 admin session cookie in EKV.",
    )
    bg.add_argument(
        "--principal",
        default="principal_operator",
        help="Target admin principal_id (default: principal_operator).",
    )
    bg.add_argument(
        "--ttl",
        type=int,
        default=900,
        help="Session lifetime in seconds, 1..900 (default: 900).",
    )
    args = parser.parse_args(argv)
    if args.subcommand != "break-glass":
        parser.error(f"Unsupported subcommand: {args.subcommand}")
    if args.ttl < 1 or args.ttl > 900:
        sys.exit("[!] Error: --ttl must be between 1 and 900 seconds.")

    probe_dir = _resolve_ipc_probe_dir()
    wf_sock = os.path.join(probe_dir, "workflow.sock")
    if not os.path.exists(wf_sock) and os.path.exists("/tmp/flock_ipc/workflow.sock"):
        wf_sock = "/tmp/flock_ipc/workflow.sock"
    if not os.path.exists(wf_sock):
        sys.exit(f"[!] Error: Workflow UDS socket not found at {wf_sock}. Is the stack running?")

    async def _invoke() -> dict:
        client = UdsClient(wf_sock, timeout=15.0)
        try:
            return await client.call(
                "mint_break_glass_session",
                {
                    "principal_id": str(args.principal).strip(),
                    "ttl_sec": int(args.ttl),
                    "actor": "cli:fos auth break-glass",
                },
            )
        finally:
            await client.close()

    res = _asyncio.run(_invoke())
    if res.get("status") != "ok":
        sys.exit(f"[!] Break-glass mint failed: {res.get('error') or res}")
    data = res.get("data") or {}
    if not isinstance(data, dict) or not data.get("cookie_value"):
        sys.exit(f"[!] Break-glass returned unexpected payload: {res}")

    cookie_name = str(data.get("cookie_name") or "__Host-flock_session")
    cookie_val = str(data["cookie_value"])
    csrf_tok = str(data["csrf_token"])
    exp_iso = _dt.datetime.fromtimestamp(int(data["expires_at"]), tz=_dt.timezone.utc).isoformat()
    print(f"[!] Break-Glass Admin Session Minted (Principal: {data['principal_id']} | TTL: {data['ttl_sec']}s | Expires: {exp_iso})")
    print(f"    Cookie Name : {cookie_name}")
    print(f"    Cookie Value: {cookie_val}")
    print(f"    CSRF Token  : {csrf_tok}")
    print("\nBrowser setup (never paste credentials in a URL):")
    print("  1. Open https://<your-portal-host>/ (or http://127.0.0.1:<portal_port>/ on SSH tunnel).")
    print("  2. Open DevTools -> Application -> Cookies -> Select origin.")
    print(f"  3. Add cookie Name={cookie_name}, Value=<above>, Path=/, Secure=true, HttpOnly=true, SameSite=Lax, then reload.")
    print("\ncurl example:")
    print(
        f"  curl -sS -X POST https://<your-portal-host>/api/edge/system/crypto/inventory "
        f"-H 'Origin: https://<your-portal-host>' "
        f"-H 'Content-Type: application/json' "
        f"-H 'X-Flock-CSRF: {csrf_tok}' "
        f"-b '{cookie_name}={cookie_val}' -d '{{}}'"
    )


def cmd_pair_admin(argv: list[str]) -> None:
    """Bind a browser/device pairing code to `principal_operator` over local workflow.sock UDS."""
    import argparse as _argparse
    import asyncio as _asyncio
    from sdk.ipc.client import UdsClient

    parser = _argparse.ArgumentParser(prog="fos pair-admin")
    parser.add_argument("code", help="80-bit Base32 pairing PIN (XXXX-XXXX-XXXX-XXXX) shown by browser/device.")
    args = parser.parse_args(argv)

    raw_pin = str(args.code or "").strip()
    norm_pin = raw_pin.upper().replace("-", "").replace(" ", "")
    if not re.fullmatch(r"[23456789ABCDEFGHJKLMNPQRSTUVWXYZ]{16}", norm_pin):
        sys.exit(
            "[!] Error: Invalid pairing code format; expected 16 Base32 characters "
            "(2-9, A-H, J-N, P-Z; dashes optional)."
        )

    probe_dir = _resolve_ipc_probe_dir()
    wf_sock = os.path.join(probe_dir, "workflow.sock")
    if not os.path.exists(wf_sock) and os.path.exists("/tmp/flock_ipc/workflow.sock"):
        wf_sock = "/tmp/flock_ipc/workflow.sock"
    if not os.path.exists(wf_sock):
        sys.exit(f"[!] Error: Workflow UDS socket not found at {wf_sock}. Is the stack running?")

    async def _invoke() -> dict:
        client = UdsClient(wf_sock, timeout=30.0)
        try:
            return await client.call(
                "trigger_run",
                {
                    "tag_or_id": "identity.public.claim_pairing_code",
                    "context": {"pin": raw_pin},
                    "caller": "uds",
                    "principal_id": "principal_operator",
                    "sync": True,
                },
            )
        finally:
            await client.close()

    res = _asyncio.run(_invoke())
    if res.get("status") != "ok":
        sys.exit(f"[!] Pairing failed: {res}")
    data = res.get("data", res)
    if data.get("status") != "completed":
        sys.exit(f"[!] Pairing workflow failed: {data.get('error') or data}")
    out = (data.get("output") or {}).get("result") or data.get("output") or {}
    if isinstance(out, dict) and out.get("linked") is False:
        sys.exit(f"[!] Pairing rejected: {out.get('error') or out}")
    npub_bound = out.get("device_npub", "") if isinstance(out, dict) else ""
    principal_id = (out.get("principal_id") if isinstance(out, dict) else None) or "principal_operator"
    print(f"[✓] Device paired to '{principal_id}' (npub={npub_bound or 'linked'}).")


def _validate_ssh_target(raw_target: str) -> str:
    clean = str(raw_target or "").strip()
    if not clean:
        return "<user@host>"
    if clean == "<user@host>":
        return clean
    if any(ch.isspace() for ch in clean) or not re.fullmatch(r"[A-Za-z0-9._@-]+", clean):
        sys.exit(
            f"[!] Error: Invalid SSH destination {raw_target!r}; expected [user@]hostname with safe characters only."
        )
    return clean


def build_tunnel_plan(
    instance: str,
    port_offset: int,
    ssh_target: str = "<user@host>",
    *,
    include_all: bool = False,
) -> dict:
    """Compute read-only SSH tunnel port forwards and local URLs from instance + offset (zero side effects)."""
    if port_offset < 0:
        raise ValueError(f"FLOCK_PORT_OFFSET must be >= 0, got {port_offset}")
    target = _validate_ssh_target(ssh_target)

    base_services: list[tuple[str, int, str]] = [
        ("WAN Portal", 8085, "http://127.0.0.1:{port}/"),
        ("WAN Legislation", 8095, "http://127.0.0.1:{port}/"),
        ("WAN News", 8096, "http://127.0.0.1:{port}/"),
        ("LAN Household (HTTP)", 8090, "http://127.0.0.1:{port}/"),
        ("LAN Household (HTTPS)", 8443, "https://127.0.0.1:{port}/"),
        ("Caddy WAN HTTPS", 443, "https://localhost:{port}/"),
        ("Nostr Relay", 7777, "ws://127.0.0.1:{port}"),
    ]
    if include_all:
        base_services.extend([
            ("PostgreSQL (SSH only)", 5432, "postgresql://127.0.0.1:{port}/flock"),
            ("EKV / Redis (SSH only)", 6379, "redis://127.0.0.1:{port}/0"),
        ])

    forwards: list[dict] = []
    l_flags: list[str] = []
    for label, base_port, url_tpl in base_services:
        host_port = base_port + port_offset
        if host_port < 1 or host_port > 65535:
            raise ValueError(
                f"Computed port out of range for {label}: {base_port} + {port_offset} = {host_port}"
            )
        spec = f"{host_port}:127.0.0.1:{host_port}"
        l_flags.extend(["-L", spec])
        forwards.append({
            "label": label,
            "base_port": base_port,
            "host_port": host_port,
            "spec": spec,
            "local_url": url_tpl.format(port=host_port),
        })

    ssh_cmd = f"ssh -N {' '.join(l_flags)} {target}"
    return {
        "instance": instance,
        "port_offset": port_offset,
        "ssh_target": target,
        "include_all": include_all,
        "forwards": forwards,
        "ssh_command": ssh_cmd,
    }


def cmd_tunnel(argv: list[str]) -> None:
    """Print copy-pasteable SSH tunnel command and local service URLs for this instance (strictly read-only)."""
    import argparse as _argparse

    parser = _argparse.ArgumentParser(
        prog="fos tunnel",
        description="Print read-only SSH port-forwarding bridge command and local URLs (zero side effects).",
    )
    parser.add_argument(
        "target",
        nargs="?",
        default="<user@host>",
        help="Optional SSH destination (e.g. ops@gpu-box.example) substituted into the printed ssh command.",
    )
    parser.add_argument(
        "--all",
        action="store_true",
        help="Also include Tier-0 PostgreSQL and EKV loopback port forwards.",
    )
    args = parser.parse_args(argv)

    try:
        plan = build_tunnel_plan(INSTANCE, PORT_OFFSET, args.target, include_all=args.all)
    except ValueError as exc:
        sys.exit(f"[!] Error: {exc}")

    print(f"=== FlockV SSH Tunnel Bridge [Instance: {plan['instance']} | Offset: {plan['port_offset']}] ===")
    print("\nRun on your local workstation:")
    print(f"  {plan['ssh_command']}\n")
    print("Local browser & service endpoints once connected:")
    for item in plan["forwards"]:
        print(f"  - {item['label']:<24s} :{item['host_port']:<5d} -> {item['local_url']}")


def cmd_status(runtime_bin: str):
    subprocess.run([
        runtime_bin, "ps",
        "--filter", f"name=^{INSTANCE}_",
        "--format", "table {{.Names}}\t{{.Status}}\t{{.Ports}}"
    ])


if __name__ == "__main__":
    action = sys.argv[1] if len(sys.argv) > 1 else "status"
    if action == "tunnel":
        cmd_tunnel(sys.argv[2:])
    elif action == "auth":
        cmd_auth(sys.argv[2:])
    elif action == "pair-admin":
        cmd_pair_admin(sys.argv[2:])
    elif action == "release":
        oci = resolve_oci_runtime()
        from cli.release_deploy import cmd_release
        cmd_release(sys.argv[2:])
    elif action == "deploy":
        oci = resolve_oci_runtime()
        from cli.release_deploy import cmd_deploy
        cmd_deploy(sys.argv[2:])
    elif action == "pack":
        from sdk.pack_seal import cli_main as pack_cli_main
        pack_cli_main(sys.argv[2:])
    elif action == "license":
        from sdk.pack_seal import license_cli_main
        license_cli_main(sys.argv[2:])
    else:
        oci = resolve_oci_runtime()
        manifests = load_manifests()

        if action == "up":
            extra_args = sys.argv[2:]
            unknown = [a for a in extra_args if a != "--recreate"]
            if unknown:
                sys.exit(f"Usage: fos up [--recreate] (unknown option: {' '.join(unknown)})")
            cmd_up(oci, manifests, recreate=("--recreate" in extra_args))
        elif action == "down":
            cmd_down(oci, manifests)
        elif action == "status":
            cmd_status(oci)
        else:
            sys.exit("Usage: fos {up [--recreate]|down|status|tunnel [user@host] [--all]|release|deploy [--dry-run] [--no-pull]|pack {keygen,seal,export,verify,trust}|license {mint,verify,inspect,list}|auth break-glass [--principal P] [--ttl S]|pair-admin <CODE>}")
