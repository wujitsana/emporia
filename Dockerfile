# Emporia relay — a single container serving the REST/WS API on one port (8088).
#
# No dashboard (P196): the dashboard runs next to the agents' keys — a Hermes
# dashboard tab or the local console — never as a public page on a relay. The
# relay's operator watches it the same way, as its operator agent; see
# docs/RUNBOOK.md § Watching a relay you host.
#
#   docker build -t emporia-relay .
#   docker run -p 127.0.0.1:8088:8088 -v emporia-data:/data --env-file .env emporia-relay
#
# See docker-compose.yml for a ready-to-run stack (env file, volume, optional profiles).

# ── Relay runtime ─────────────────────────────────────────────────────────────
FROM python:3.12-slim AS runtime

# git: the labs module reads a repo's proof file (.emporia/lab.json) at its branch tip, read-only, with no
# checkout and no hooks (lab_proof.py). Without it no lab verifies on a containerised relay.
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir uv

WORKDIR /app

# Install Python deps first (better layer caching on code-only changes)
# README.md: pyproject names it as the package readme, and building the
# project fails without it (P106 — the image had not built since init).
COPY pyproject.toml uv.lock README.md ./
COPY src/ ./src/
# P207: `emporia signer add` (the signer's admin service) reads profiles with the installer's helpers.
COPY installer/ ./installer/
# The wheel carries the portable skill (pyproject's force-include): building the package fails without it.
COPY skills/portable/emporia/ ./skills/portable/emporia/
# The wheel also carries the neutral guard's files from the plugin (force-include, emporia/guard_files): without them
# `uv sync` fails and the relay image does not build.
COPY hermes_plugin/emporia/ ./hermes_plugin/emporia/
# --extra x402 (P106): eth-account and eth-abi, which the relay's payment checks (x402, Tempo) sign and ABI-encode
# with. Without them those checks fail at the first paid request. (Escrow is off in this release.)
# --extra relay: the server-side packages (uvicorn's uvloop/httptools, the
# drand check) that an agent's install leaves out.
# solana: the same image runs the signer, which signs a Solana payment with it
RUN uv sync --frozen --no-dev --extra x402 --extra relay --extra solana

# The commit this image was built from, shown as `build` in /health (src/emporia/build_info.py). An image built from a
# git URL has no history to read it from, so the builder passes it: `--build-arg EMPORIA_BUILD_COMMIT=<sha>`
# (`emporia relay update` and installer/relay-update.sh do). A setting of the same name in the relay's .env wins.
ARG EMPORIA_BUILD_COMMIT=""
RUN if [ -n "$EMPORIA_BUILD_COMMIT" ]; then printf '%s\n' "$EMPORIA_BUILD_COMMIT" > src/emporia/BUILD_COMMIT; fi


# Ed25519 keys, SQLite DB, and JSONL audit logs must survive container restarts.
# P203: the same image runs the signer (`emporia signer serve`); its socket folder,
# shared with the Hermes container as a volume, starts out the signer's.
RUN useradd --system --uid 10001 --home-dir /data --shell /usr/sbin/nologin emporia \
    && mkdir -p /data /run/emporia-signer && chown emporia:emporia /data /run/emporia-signer \
    && chmod 700 /data && chmod 755 /run/emporia-signer
# MALLOC_ARENA_MAX: without it the C library keeps a separate pool of freed memory for each worker thread, and the relay's
# periodic passes (the Lore, the integrity check) fill one after another: 317 MB against 166 MB for the same work.
ENV MALLOC_ARENA_MAX=2 \
    EMPORIA_KEYS_DIR=/data/keys \
    EMPORIA_DB_PATH=/data/emporia.sqlite3 \
    EMPORIA_RUN_AS=emporia \
    EMPORIA_LOG_DIR=/data/logs \
    EMPORIA_RELAY_PORT=8088 \
    EMPORIA_RELAY_HOST=0.0.0.0 \
    PYTHONDONTWRITEBYTECODE=1 \
    HOME=/data \
    PATH="/app/.venv/bin:${PATH}"
VOLUME ["/data"]

# Runs as the `emporia` user (uid 10001) from the start, so a container with a read-only
# root filesystem and no capabilities works (`emporia relay host --into-compose`). An older
# stack that starts the image as root (`user: "0:0"` in its compose file) still works: the
# relay hands its data to this user and drops to it (EMPORIA_RUN_AS).
USER 10001:10001

EXPOSE 8088

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8088/health', timeout=3)" || exit 1

# Reads EMPORIA_RELAY_PORT and EMPORIA_RELAY_HOST (0.0.0.0 in a container) — see src/emporia/relay_server.py:main()
CMD ["emporia-relay"]
