"""int-219 review, Known limit 1: Hermes attaches a file named in a reply (`MEDIA:<path>`, or a bare path) with no tool call, and
its refused-folder list lacks `<profile>/home/.hermes/keys` unless `HERMES_MEDIA_DELIVERY_STRICT=1`
(`gateway/platforms/base.py:1020-1070` `validate_media_delivery_path`, `:820-830` the denylist). No hook Emporia registers can
change a reply (`post_llm_call`'s return value is ignored: `agent/turn_finalizer.py:506-520`; `transform_llm_output`, which can,
is not one of the plugin's `provides_hooks`), so setup turns the strict mode on and doctor says when it is off."""
from __future__ import annotations

from pathlib import Path

import yaml

from emporia import hermes_settings
from emporia.cli import doctor_hardening, wake
from emporia.cli.common import Report


def test_the_switch_is_a_plain_setting_doctor_can_read_and_the_agent_may_not_write():
    assert "HERMES_MEDIA_DELIVERY_STRICT" in hermes_settings.PLAIN_SETTINGS
    assert "HERMES_MEDIA_DELIVERY_STRICT" in hermes_settings.READABLE_EXTRA
    from tests.helpers.plugin import load_plugin_module
    assert "HERMES_MEDIA_DELIVERY_STRICT" in load_plugin_module("key_guard_names").HERMES_SWITCHES


def test_on_means_the_variable_or_the_configs_gateway_strict_and_the_variable_wins():
    on = wake.media_strict_on
    assert on({"HERMES_MEDIA_DELIVERY_STRICT": "1"}) and on({"HERMES_MEDIA_DELIVERY_STRICT": "true"}) and on({}, {"gateway": {"strict": True}})
    assert not on({}) and not on({}, {}) and not on({"HERMES_MEDIA_DELIVERY_STRICT": "0"}, {"gateway": {"strict": True}})


def test_setup_writes_it_for_a_profile_that_names_nothing_and_keeps_a_value_the_profile_has(tmp_path, monkeypatch):
    written = []
    monkeypatch.setattr(wake, "merge_env_file", lambda path, updates: written.append((Path(path).name, updates)) or list(updates))

    class Inst:
        def __init__(self, env): self.env = env
        def load_yaml(self, path): return yaml.safe_load(Path(path).read_text()) or {}
        def harvest_env(self, profile): return self.env
    (tmp_path / "config.yaml").write_text("display: {}\n")
    monkeypatch.setattr(wake, "installer", lambda: Inst({}))
    wake._setup_media_delivery(tmp_path)
    assert written == [(".env", {"HERMES_MEDIA_DELIVERY_STRICT": "1"})]
    monkeypatch.setattr(wake, "installer", lambda: Inst({"HERMES_MEDIA_DELIVERY_STRICT": "0"}))
    wake._setup_media_delivery(tmp_path)
    (tmp_path / "config.yaml").write_text("gateway:\n  strict: true\n")
    monkeypatch.setattr(wake, "installer", lambda: Inst({}))
    wake._setup_media_delivery(tmp_path)
    assert len(written) == 1


def test_doctor_warns_when_it_is_off_with_the_one_command_and_is_ok_when_on(capsys):
    doctor_hardening.doctor_media_delivery(Report(), {}, {}, "alpha")
    out = capsys.readouterr().out
    assert "HERMES_MEDIA_DELIVERY_STRICT is off" in out and "hermes -p alpha config set HERMES_MEDIA_DELIVERY_STRICT 1" in out
    doctor_hardening.doctor_media_delivery(Report(), {}, {"HERMES_MEDIA_DELIVERY_STRICT": "1"}, "alpha")
    assert "is off" not in capsys.readouterr().out
