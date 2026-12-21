# FlockV OS (Core-14)

Declarative, PostgreSQL-backed microkernel OS for sovereign workflows, AI agents, rooms, and Enterprise Portal UI.

## Quickstart (Local Laptop / CPU-Only)

1. Copy `flock.env.example` to `flock.env` and set:
   - `FLOCK_INSTANCE=flock`
   - `FLOCK_HOST_ROOT=/absolute/path/to/this/repo`
   - `FLOCK_IPC_DIR=/tmp/flock_ipc`
   - `FLOCK_HF_CACHE_DIR=/absolute/path/to/hf_cache`
   - `FLOCK_PORT_OFFSET=0` (or e.g. `20000` for side-by-side testing)
   - `FLOCK_INFERENCE_MANAGE_CONTAINERS=false` (if not managing local GPU containers)
2. Boot the stack:
   ```bash
   ./fos up
   ```
   Virgin `init.sql` seeds `http.portal` with `public_host = "localhost"` and `http.caddy` disabled so no public FQDN or ports 80/443 are required on first boot.
3. Open `http://localhost:<8085 + FLOCK_PORT_OFFSET>` and pair your admin device:
   ```bash
   ./fos pair-admin <CODE>
   ```
