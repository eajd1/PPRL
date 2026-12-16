"""Synthetic demo setup keeps registry credentials in the appropriate places."""
import importlib.util
from pathlib import Path

import pytest
from dotenv import dotenv_values


def test_demo_setup_uses_registry_without_static_hospital_hashes(tmp_path, monkeypatch, capsys):
    source = Path(__file__).resolve().parents[1] / "scripts" / "setup_demo.py"
    spec = importlib.util.spec_from_file_location("synthetic_demo_setup", source)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "__file__", str(tmp_path / "backend" / "scripts" / "setup_demo.py"))
    module.main()
    broker = dotenv_values(tmp_path / ".env.broker")
    assert "BROKER_HOSPITAL_TOKEN_HASHES" not in broker
    assert broker["BROKER_ADMIN_TOKEN_HASH"]
    assert "PPRL_BROKER_CREDENTIALS" in dotenv_values(tmp_path / ".env")
    assert broker["BROKER_ADMIN_TOKEN_HASH"] not in capsys.readouterr().out
    with pytest.raises(SystemExit, match="Configuration already exists"):
        module.main()
