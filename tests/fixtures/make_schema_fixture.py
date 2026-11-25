"""Regenerates `schema_<version>.sql` from a release tag: its `schema_sql.SCHEMA_SQL`, verbatim.

    python3 tests/fixtures/make_schema_fixture.py v2.1.0 66      (from the repository root)
"""
import subprocess
import sys
from pathlib import Path


def main(tag: str, version: str) -> Path:
    source = subprocess.run(["git", "show", f"{tag}:src/emporia/schema_sql.py"], check=True, capture_output=True,
                            text=True).stdout
    scope: dict = {}
    exec(compile(source, f"{tag}:schema_sql.py", "exec"), scope)      # noqa: S102 — our own file at a release tag
    out = Path(__file__).parent / f"schema_{version}.sql"
    out.write_text(f"-- schema_sql.SCHEMA_SQL of tag {tag} (schema version {version}), verbatim. "
                   f"Made by tests/fixtures/make_schema_fixture.py.\n{scope['SCHEMA_SQL']}")
    return out


if __name__ == "__main__":
    print(main(*sys.argv[1:3]))
