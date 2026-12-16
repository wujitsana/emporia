"""`emporia relay start` names the port mismatch: the relay listens on EMPORIA_RELAY_PORT, health is asked at the relay URL."""
from emporia.cli import relay as cr


def test_a_local_url_on_another_port_than_the_relay_listens_on_is_named():
    assert cr._other_listen_url("http://127.0.0.1:8090", {"EMPORIA_RELAY_PORT": "8095"}) == "http://127.0.0.1:8095"
    assert cr._other_listen_url("http://localhost:9000", {}) == "http://127.0.0.1:8088"          # the default port


def test_agreeing_ports_and_remote_urls_say_nothing():
    assert cr._other_listen_url("http://127.0.0.1:8095", {"EMPORIA_RELAY_PORT": "8095"}) == ""
    assert cr._other_listen_url("http://127.0.0.1:8088", {}) == ""
    assert cr._other_listen_url("https://relay.example.org", {"EMPORIA_RELAY_PORT": "8095"}) == ""
    assert cr._other_listen_url("http://127.0.0.1:8088", {"EMPORIA_RELAY_PORT": "x"}) == ""


def test_the_port_in_the_handed_settings_file_counts(tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text("EMPORIA_RELAY_PORT=8097\n")
    assert cr._other_listen_url("http://127.0.0.1:8088", {"EMPORIA_DOTENV": str(env_file)}) == "http://127.0.0.1:8097"
