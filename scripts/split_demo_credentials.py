"""Prepare per-hospital demo credentials without replacing existing files."""
import json
from pathlib import Path
import re

from dotenv import dotenv_values


def main(root=None):
    root = Path(root) if root is not None else Path(__file__).resolve().parents[1]
    values = dotenv_values(root / ".env")
    try:
        credentials = json.loads(values.get("PPRL_BROKER_CREDENTIALS") or "{}")
    except (TypeError, ValueError):
        raise SystemExit("Invalid demo broker credentials configuration") from None
    if not isinstance(credentials, dict) or not credentials or any(
        not isinstance(site, str) or not re.fullmatch(r"[0-9]+", site) or
        not isinstance(secret, str) or not secret for site, secret in credentials.items()
    ):
        raise SystemExit("Configure numeric demo hospitals and their service credentials first")
    for site, secret in credentials.items():
        path = root / f".env.local-hospital{site}"
        if path.exists():
            try:
                existing = json.loads(dotenv_values(path).get("PPRL_BROKER_CREDENTIALS") or "{}")
            except (TypeError, ValueError):
                raise SystemExit(f"Invalid existing configuration for hospital {site}; no files were changed") from None
            if existing != {site: secret}:
                raise SystemExit(f"Existing credentials for hospital {site} differ; no files were changed")
    for site, secret in credentials.items():
        path = root / f".env.local-hospital{site}"
        if not path.exists():
            with path.open("x", encoding="utf-8") as handle:
                handle.write("PPRL_BROKER_CREDENTIALS='" + json.dumps({site: secret}) + "'\n")
    print("Per-hospital demo credential files are ready; no credentials were printed.")


if __name__ == "__main__":
    main()
