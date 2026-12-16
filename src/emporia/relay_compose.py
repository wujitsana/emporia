"""The single-file relay stack (`compose.yaml` written by `emporia relay host`): the relay, Caddy in front of
it when there is a domain, and the optional admin agent."""

from __future__ import annotations

MARK = "# Made by `emporia relay host`"
# The address this machine's own agents and dashboard reach it on; 8088 stays
# free for a relay run with `emporia relay start`.
LOCAL_PORT = 8089
CADDY_IMAGE = "caddy:2.8"
# The relay's address from a container on the same stack (the admin agent).
INSIDE_URL = "http://relay:8088"


# The single-file stack (`compose.yaml`) has its own network: a fixed subnet, Caddy at a fixed address on it. A
# relay with no bundled proxy believes only the subnet's gateway (this machine's own proxy, through its port).
STACK_SUBNET = "172.29.232.0/24"
STACK_PROXY_IP = "172.29.232.10"
STACK_GATEWAY = "172.29.232.1"


def compose_yaml(build: str, https: bool, admin: str = "", log_env: dict[str, str] | None = None) -> str:
    """`build` and `admin` (a Hermes profile folder) are relative to the compose file. The relay's log bound
    (EMPORIA_RELAY_LOG_MB) is read from `log_env` (the relay folder's .env, then the command's environment), else the default."""
    from emporia.log_rotation import docker_options, total_mb
    log_size, log_files = docker_options(log_env)
    log_mb = total_mb(log_env)[0]
    proxy = f"""
  # https in front of the relay: Caddy gets and renews the certificate itself.
  https:
    image: {CADDY_IMAGE}
    restart: unless-stopped
    ports:
      - "80:80"
      - "443:443"
    volumes:
      - ./Caddyfile:/etc/caddy/Caddyfile:ro
      - caddy-data:/data
    networks:
      default:
        ipv4_address: {STACK_PROXY_IP}
    depends_on:
      - relay
""" if https else ""
    agent = f"""
  # A Hermes agent that administers the relay, in Docker beside it, never on
  # the host: docker compose --profile admin up -d. On this stack's own
  # network, it reaches the relay at {INSIDE_URL} and nothing on the host.
  admin:
    profiles: ["admin"]
    image: ${{HERMES_IMAGE:-nousresearch/hermes-agent:latest}}
    restart: unless-stopped
    depends_on:
      - relay
    volumes:
      - {admin}:/opt/data
    command: ["gateway", "run"]
""" if admin else ""
    return f"""{MARK} — re-running it rewrites this file.
# Start: docker compose up -d     Logs: docker compose logs -f relay
name: emporia-relay
services:
  relay:
    build: {build}
    image: emporia-relay
    restart: unless-stopped
    user: "0:0"   # starts as root to hand its data to the image's user, then drops to it
    env_file:
      - .env
    ports:
      # This machine only. Others reach it through https{"" if https else " — your own proxy"}.
      - "127.0.0.1:{LOCAL_PORT}:8088"
    environment:
      - EMPORIA_RELAY_ENV_FILE=/app/relay.env
      # P270: believe X-Forwarded-For from the proxy only: {"Caddy, at its fixed address on this stack's network" if https else "your proxy, which reaches the port above from this network's gateway"}.
      # Without it every client counts as the proxy's address and shares one
      # rate limit (10 sign-ins a minute for the whole internet).
      - FORWARDED_ALLOW_IPS={STACK_PROXY_IP if https else STACK_GATEWAY}
    volumes:
      - emporia-data:/data     # its identity and database: never delete
      - ./.env:/app/relay.env:ro   # who may use it, re-read when it changes
    logging:
      driver: json-file
      options:
        max-size: "{log_size}"      # EMPORIA_RELAY_LOG_MB ({log_mb} MB) over {log_files} files, read from the relay folder's .env when this file was written
        max-file: "{log_files}"
{proxy}{agent}
volumes:
  emporia-data:
{"  caddy-data:" if https else ""}
networks:
  default:
    ipam:
      config:
        - subnet: {STACK_SUBNET}
"""
