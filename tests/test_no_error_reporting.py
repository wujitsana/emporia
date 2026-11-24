"""The relay sends no error reports to a third party: a leftover SENTRY_DSN is ignored and named once."""
import subprocess
import sys
from pathlib import Path

from emporia import agent_env

REPO = Path(__file__).resolve().parent.parent


def test_a_relay_with_a_sentry_dsn_imports_no_sentry_module():
    code = ("import sys; import emporia.relay_server, emporia.logging_config; "
            "assert not [m for m in sys.modules if m.split('.')[0].startswith('sentry')], 'sentry imported'; "
            "assert not hasattr(emporia.logging_config, 'configure_sentry')")
    env = {"PATH": "/usr/bin:/bin", "SENTRY_DSN": "https://k@o0.ingest.sentry.io/0", "EMPORIA_NO_DOTENV": "1",
           "PYTHONPATH": f"{REPO / 'src'}:{REPO}"}
    out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr[-800:]


def test_the_retired_telemetry_settings_are_named():
    env = {"SENTRY_DSN": "https://k@o0.ingest.sentry.io/0", "SENTRY_ENVIRONMENT": "prod", "SENTRY_TRACES_SAMPLE_RATE": " "}
    assert agent_env.retired_telemetry(env) == ["SENTRY_DSN", "SENTRY_ENVIRONMENT"]
    assert agent_env.retired_telemetry({}) == []
    assert all(agent_env.is_retired(n) for n in agent_env.TELEMETRY_NAMES)


def test_the_relay_says_once_at_startup_that_the_dsn_is_no_longer_used():
    env = {"PATH": "/usr/bin:/bin", "SENTRY_DSN": "https://k@o0.ingest.sentry.io/0", "EMPORIA_NO_DOTENV": "1",
           "PYTHONPATH": f"{REPO / 'src'}:{REPO}"}
    out = subprocess.run([sys.executable, "-c", "import emporia.relay_server"], env=env, capture_output=True,
                         text=True, timeout=120)
    assert out.returncode == 0, out.stderr[-800:]
    assert out.stderr.count("SENTRY_DSN set but no longer used") == 1, out.stderr[-800:]
    assert "sends no error reports to outside services" in out.stderr
