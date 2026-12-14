from types import SimpleNamespace

from b3_agent import cli
from b3_agent.advanced import ADVANCED_COMMANDS, handle_advanced
from b3_agent.config import Config
from b3_agent.connect import connect_provider


def _agent():
    return SimpleNamespace(config=Config())


def test_provider_commands_dispatch():
    assert {"/providers", "/provider", "/connect", "/disconnect", "/auth"} <= set(ADVANCED_COMMANDS)
    assert "nous" in handle_advanced(_agent(), "/providers", "")
    assert "nous" in handle_advanced(_agent(), "/auth", "")
    assert "https://portal.nousresearch.com" in handle_advanced(_agent(), "/connect", "nous")
    assert "https://portal.nousresearch.com" in handle_advanced(_agent(), "/auth", "nous")


def test_setup_flag_and_subcommand(monkeypatch):
    assert cli.build_parser().parse_args(["--setup"]).setup is True
    monkeypatch.setattr(cli, "setup_wizard", lambda config: True)
    assert cli.main(["--setup"]) == 0
    monkeypatch.setattr(cli, "_provider_setup", lambda config: 0)
    assert cli.main(["setup"]) == 0


def test_ollama_setup_needs_no_key(monkeypatch):
    monkeypatch.setattr(Config, "save_env", lambda self, path=".env": None)
    answers = iter(["3", "llama3.1"])
    config = Config(api_key="old-secret")
    assert cli.setup_wizard(config, input_fn=lambda prompt="": next(answers), getpass_fn=lambda prompt="": (_ for _ in ()).throw(AssertionError("key asked"))) is True
    assert config.provider == "ollama" and config.api_key == "ollama"


def test_nous_connect_prints_portal_and_cancel_saves_nothing():
    out = []
    config = Config(provider="openrouter")
    result = connect_provider(config, "nous", getpass_fn=lambda prompt="": "", print_fn=out.append)
    assert "https://portal.nousresearch.com" in "\n".join(out)
    assert "credits" in "\n".join(out)
    assert result == "Cancelled; nothing saved." and config.provider == "openrouter"


def test_nous_connect_saves_only_after_ping(monkeypatch):
    monkeypatch.setattr(Config, "save_env", lambda self, path=".env": None)
    store = type("S", (), {"values": {}, "set": lambda self, n, k: self.values.__setitem__(n, k)})()
    config = Config()
    failed = connect_provider(config, "nous", getpass_fn=lambda prompt="": "test-key", ping_fn=lambda probe: (False, "nope"), store=store, print_fn=lambda text: None)
    assert "Nothing saved" in failed and store.values == {} and config.provider != "nous"
    result = connect_provider(config, "nous", getpass_fn=lambda prompt="": "test-key", ping_fn=lambda probe: (True, "ok"), store=store, print_fn=lambda text: None)
    assert "Connected Nous Portal" in result and store.values == {"nous": "test-key"}
    assert config.provider == "nous" and config.base_url == "https://inference-api.nousresearch.com/v1"


def test_setup_wizard_offers_nous(capsys, monkeypatch):
    monkeypatch.setattr(Config, "save_env", lambda self, path=".env": None)
    assert cli.setup_wizard(Config(), input_fn=lambda prompt="": "4", getpass_fn=lambda prompt="": "") is False
    assert "Nous Portal" in capsys.readouterr().out





































