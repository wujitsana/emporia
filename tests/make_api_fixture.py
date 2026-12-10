"""Makes `tests/fixtures/api_<PREVIOUS_TAG>/` (routes, OpenAPI facts, MCP tools) from the previous release's own source.

Run it from the repository root, once, at the release tag (the lead does this when the tag is cut):

    EMPORIA_NO_DOTENV=1 .venv/bin/python tests/make_api_fixture.py            # the tag in tests/previous_release.py
    EMPORIA_NO_DOTENV=1 .venv/bin/python tests/make_api_fixture.py v2.1.2     # a named tag

It extracts `src/` of the tag from the repository into a temporary folder, dumps the tag's surface with
`tests/api_dump.py --src <it>` in a subprocess (so nothing of the tag is imported here), and writes one sorted JSON
list per dump. It also starts the removal list for the release after it, `api_removals_since_<tag>.json`, empty,
unless that file exists (it never overwrites one). The files written are what `tests/test_api_surface.py` compares
this tree against; the older `api_v*` folder of an earlier tag is left to whoever still reads it.
"""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures"


def make(tag: str) -> Path:
    archive = subprocess.run(["git", "-C", str(ROOT), "archive", tag, "src"], capture_output=True)
    if archive.returncode:
        raise SystemExit(f"tag {tag} is not in this checkout: {archive.stderr.decode()[-300:]}")
    with tempfile.TemporaryDirectory() as tmp:
        with tarfile.open(fileobj=io.BytesIO(archive.stdout)) as tar:
            tar.extractall(tmp, filter="data")
        env = {k: v for k, v in os.environ.items() if not k.startswith(("EMPORIA_", "HERMES_"))}
        env.update(EMPORIA_NO_DOTENV="1", PYTHONPATH=str(Path(tmp) / "src"), HOME=tmp,      # its own database and keys
                   EMPORIA_DB_PATH=str(Path(tmp) / "emporia.sqlite3"), EMPORIA_KEYS_DIR=str(Path(tmp) / "keys"),
                   EMPORIA_LOG_DIR=str(Path(tmp) / "logs"))
        done = subprocess.run([sys.executable, str(ROOT / "tests" / "api_dump.py"), "--src", str(Path(tmp) / "src")],
                              capture_output=True, text=True, env=env, cwd=tmp, timeout=300)
        if done.returncode:
            raise SystemExit(f"the dump of {tag} failed:\n{done.stderr[-3000:]}")
    dumps = json.loads(done.stdout)
    out = FIXTURES / f"api_{tag}"
    out.mkdir(exist_ok=True)
    for name, lines in dumps.items():
        lines = sorted(set(lines))
        (out / f"{name}.json").write_text(json.dumps(lines, indent=0, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"{out / (name + '.json')}: {len(lines)} lines")
    removals = FIXTURES / f"api_removals_since_{tag}.json"
    if not removals.exists():
        removals.write_text("[]\n", encoding="utf-8")
        print(f"{removals}: started empty")
    return out


if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))
    from tests.previous_release import PREVIOUS_TAG
    make(sys.argv[1] if len(sys.argv) > 1 else PREVIOUS_TAG)
