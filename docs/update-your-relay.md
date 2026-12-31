# Update your relay

A person starts every update. No relay updates by itself. `emporia relay status`, in your own terminal, says when a newer
release is out.

## How does your relay run?

| You see | Your relay is | Section |
|---|---|---|
| `~/.emporia/compose.snippet.yaml` (made by `emporia relay host --into-compose`) | Docker, pinned to a commit | [Docker](#docker) |
| `~/emporia-relay/emporia-relay.service`; `systemctl status emporia-relay` answers | A system service (`--run service`) | [System service](#system-service) |
| `~/emporia-relay/compose.yaml` (made by `emporia relay host --run docker`) | Docker built from a local checkout | [Local checkout](#docker-built-from-a-local-checkout) |
| You start it with `emporia relay start` | A local relay | [Local relay](#a-local-relay) |

If you named another folder at setup, look there and add `--dir FOLDER` to the commands. A command for the wrong
layout changes nothing and says which one is yours.

## Docker

On the host (it needs Docker, python3 and curl or wget; no Emporia install), in the folder of the compose file the
relay runs from:

```
curl -fsSLO https://raw.githubusercontent.com/wujitsana/emporia/main/installer/relay-update.sh && sh relay-update.sh --check
sh relay-update.sh
```

Add `--sudo` to both if your user cannot run Docker (or if an earlier update used it), and `-f FILE` once for each
extra compose file.

## System service

On the server, as a person with `sudo` (it needs `uv`, python3 and curl or wget):

```
curl -fsSLO https://raw.githubusercontent.com/wujitsana/emporia/main/installer/relay-update.sh && sh relay-update.sh --layout service --check
sh relay-update.sh --layout service
```

The script runs the release's own `emporia relay update` through `uvx`: a service relay is only updated by the code
it is moving to. An installed `emporia relay update` of an older commit refuses, and prints the `uvx` command.

## What to expect

- `--check` changes nothing. Its last line says it looks good and gives the command for the release it checked, or
  what to fix first. The database, the connected agents, free disk space and the new code are checked by the real run.
- The real run builds or fetches the new code while the old relay serves, then stops the relay for some minutes:
  backup, database upgrade, start. It asks y/N only when the database changes (`--yes` answers it).
- It ends with `SAME RELAY, NEW BUILD - DONE` and the steps to go back. Keep that output.
- `--keep-backups N` (default 5), `--backup-dir`, `--service` and `--container` change the defaults.

## On STOP

- `STOP:` (exit 1): nothing was changed. The line names the cause. Fix it and run the check again. Agents older than
  the release serves: ask their people to update, or add `--allow-older`. Root-owned settings files: run the `chown`
  line it prints.
- `ROLLED BACK` (exit 3): the new code failed a check and the old relay runs again.
- `THE RELAY MAY BE STOPPED` (exit 4): do the printed steps, in order. Delete nothing.

## How to go back

Run the rollback steps the update printed. The data backup is in `~/emporia-backups` (Docker), or in
`emporia-backups` beside the relay's folder (service). Restore it only if the database upgrade ran: an older release
does not open a newer database, and what was written after the upgrade is lost. After a restore, agents that saw a
later transparency log report "the log shrank" (see the [RUNBOOK](RUNBOOK.md)).

## What is trusted

- The script comes from the tip of `main` in `github.com/wujitsana/emporia`, not from a release. It reads
  `releases.json` on `main` for the newest release's commit.
- The update steps (Docker: `relay_update.py` and the image; service: the `uvx` package) come from that release
  commit, which GitHub must report as on `main`.
- All of it comes over https from GitHub. Nothing is signed: who can write to `main` there decides what runs. A
  build also takes base images from Docker Hub and Python packages from PyPI.
- To name the commit yourself, put its full 40 characters after the command: `sh relay-update.sh <sha>`. To read the
  script before you run it, download it first. Nothing about your relay is sent.

## Docker built from a local checkout

This relay has no pinned commit, so the update command does not move it. In the checkout it was built from (the
`build:` line in `compose.yaml` names it), on `main`:

```
git pull --ff-only
```

Then in the relay's folder:

```
docker compose exec relay emporia relay db backup
docker compose build relay
docker compose stop relay
docker compose run --rm --no-deps relay emporia relay upgrade --yes
docker compose up -d relay
```

To go back: check out the earlier commit, restore the database if the upgrade changed it
(see the [RUNBOOK](RUNBOOK.md)), then build and start.

## A local relay

It runs your install's own code. Update that, then restart the relay on it. On Hermes, type `hermes emporia` in place
of `emporia`:

```
emporia update
emporia relay stop
emporia relay upgrade
emporia relay start
```

`relay upgrade` backs the database up first when it has something to change. To go back: `emporia update --rollback`
(a managed or Hermes install; a checkout uses `git checkout`), and restore that backup with
`emporia relay db restore` while the relay is stopped.
