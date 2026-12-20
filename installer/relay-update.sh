#!/bin/sh
# Update an Emporia relay that runs in Docker to a newer release commit, keeping its identity and history.
# POSIX sh; needs Docker, python3 (stdlib only) and curl (or wget). This is a thin caller: the steps live in ONE place,
# src/emporia/relay_update.py (the same code `emporia relay update` runs for a service relay), fetched here at the commit
# you are moving to, so nothing of Emporia needs to be installed on the host.
#
#   SHA=<full 40-character commit>
#   curl -fsSLO https://raw.githubusercontent.com/wujitsana/emporia/$SHA/installer/relay-update.sh
#   sh relay-update.sh --check $SHA        # prints every step and command; changes nothing
#   sh relay-update.sh $SHA                # does it (add --sudo only if your user cannot run docker, --yes to skip the schema question)
#
# Run it in the folder of the compose file the relay runs from (add -f FILE once per extra compose file). With no commit it
# moves to the newest release named in releases.json on main, its steps fetched at that release's commit. It stops before
# changing anything if registered agents are older than the target supports (--allow-older goes on), checks the new code on
# a side port before it serves, and puts the old relay back by itself when a check fails (the previous image tag is kept;
# the data is restored from this run's backup when the database was upgraded). It never runs by itself: you start it. Options: see `python3 relay_update.py --help`.
set -eu

REPO="${EMPORIA_UPDATE_REPO:-wujitsana/emporia}"
RAW="${EMPORIA_UPDATE_RAW:-https://raw.githubusercontent.com}"

die() { echo "STOP: $*" >&2; exit 1; }

# the one positional argument is the commit; every option goes to relay_update.py as it is
SHA=""
skip=0
for a in "$@"; do
  if [ "$skip" = 1 ]; then skip=0; continue; fi
  case "$a" in
    --dir|--service|--container|--backup-dir|--keep-backups|-f) skip=1 ;;
    -h|--help) echo "usage: sh relay-update.sh [options] [<full 40-character commit sha>]  (options: python3 relay_update.py --help)"; exit 0 ;;
    -*) ;;
    *) [ -z "$SHA" ] || die "one commit only"; SHA="$a" ;;
  esac
done
if [ -n "$SHA" ] && ! printf '%s' "$SHA" | grep -Eq '^[0-9a-f]{40}$'; then
  die "a full 40-character commit sha is needed (Docker cannot build from a short one); got '$SHA'"
fi
command -v python3 >/dev/null 2>&1 || die "python3 is needed to run the update steps (stdlib only; any 3.9 or newer)"

WORK="$(mktemp -d "${TMPDIR:-/tmp}/emporia-update.XXXXXX")" || die "could not make a temporary folder"
trap 'rm -rf "$WORK"' EXIT INT TERM
fetch() {
  if command -v curl >/dev/null 2>&1; then curl -fsSL "$1" -o "$2" || die "could not fetch $1"
  elif command -v wget >/dev/null 2>&1; then wget -qO "$2" "$1" || die "could not fetch $1"
  else die "curl or wget is needed to fetch the update steps"; fi
}

if [ -z "$SHA" ]; then
  # no commit given: the newest release releases.json names on main, and the steps fetched at that release, never at main
  fetch "$RAW/$REPO/main/releases.json" "$WORK/releases.json"
  SHA="$(python3 -c '
import json, re, sys
try:
    data = json.load(open(sys.argv[1]))
    item = data.get("latest") or (data.get("releases") or [{}])[-1]
    sha = item.get("sha", "")
except Exception:
    sha = ""
print(sha if re.fullmatch("[0-9a-f]{40}", sha or "") else "")
' "$WORK/releases.json")"
  [ -n "$SHA" ] || die "releases.json on main names no release commit; give the commit: sh relay-update.sh <full sha>"
  set -- "$@" "$SHA"
fi
fetch "$RAW/$REPO/$SHA/src/emporia/relay_update.py" "$WORK/relay_update.py"

python3 "$WORK/relay_update.py" --layout docker "$@"
