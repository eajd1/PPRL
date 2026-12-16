import importlib.util
import json
from pathlib import Path

import pytest
from dotenv import dotenv_values


def test_splits_credentials_without_overwriting(tmp_path, capsys):
    script = Path(__file__).resolve().parents[2] / "scripts/split_demo_credentials.py"
    spec = importlib.util.spec_from_file_location("split_demo_credentials", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    mapping = {"1": "synthetic-one", "2": "synthetic-two"}
    (tmp_path / ".env").write_text("PPRL_BROKER_CREDENTIALS='" + json.dumps(mapping) + "'\n")
    module.main(tmp_path)
    for site in mapping:
        values = dotenv_values(tmp_path / f".env.local-hospital{site}")
        assert json.loads(values["PPRL_BROKER_CREDENTIALS"]) == {site: mapping[site]}
    assert "synthetic-one" not in capsys.readouterr().out
    second = tmp_path / ".env.local-hospital2"
    second.write_text("PPRL_BROKER_CREDENTIALS='{\"2\":\"different\"}'\n")
    before = (tmp_path / ".env.local-hospital1").read_text()
    with pytest.raises(SystemExit):
        module.main(tmp_path)
    assert (tmp_path / ".env.local-hospital1").read_text() == before
