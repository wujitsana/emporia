"""K4: a key source that fails says its exit code, never what the command printed on stderr."""

import sys

import pytest

from emporia import key_source


def test_a_failing_cmd_source_does_not_repeat_its_stderr():
    leak = "vault token ops_" + "x" * 40
    ref = f"cmd:{sys.executable} -c \"import sys; sys.stderr.write('{leak}'); sys.exit(3)\""
    with pytest.raises(key_source.KeySourceError) as e:
        key_source.read_bytes(ref)
    assert "exit 3" in str(e.value) and "ops_" not in str(e.value) and "vault token" not in str(e.value)


def test_a_harmless_stderr_is_still_shown_to_the_person():
    ref = f"cmd:{sys.executable} -c \"import sys; sys.stderr.write('not signed in'); sys.exit(1)\""
    with pytest.raises(key_source.KeySourceError, match="not signed in"):
        key_source.read_bytes(ref)
