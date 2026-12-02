"""Create local hospital database credentials without printing or replacing secrets."""
from pathlib import Path
import os
import secrets
from urllib.parse import quote


def configure(root):
    root = Path(root)
    postgres = root / ".env.hospital-postgres"
    backend = root / ".env.hospital-db"
    if backend.exists() and not postgres.exists():
        raise ValueError("Hospital database settings already exist without the PostgreSQL settings. Restore the matching settings instead of generating new credentials.")
    if not postgres.exists():
        contents = ("POSTGRES_USER=hospital_admin\n"
                    f"POSTGRES_PASSWORD={secrets.token_hex(32)}\n"
                    "POSTGRES_DB=hospital_data\n"
                    "HOSPITAL_DB_USER=hospital_app\n"
                    f"HOSPITAL_DB_PASSWORD={secrets.token_hex(32)}\n")
        descriptor = os.open(postgres, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as output:
            output.write(contents)
    if not backend.exists():
        values = {}
        for line in postgres.read_text(encoding="utf-8").splitlines():
            if line.strip() and not line.lstrip().startswith("#"):
                key, value = line.split("=", 1)
                values[key.strip()] = value.strip()
        required = ["POSTGRES_USER", "POSTGRES_PASSWORD", "POSTGRES_DB", "HOSPITAL_DB_USER", "HOSPITAL_DB_PASSWORD"]
        if any(not values.get(key) or "REPLACE" in values[key] for key in required):
            raise ValueError("Complete the hospital PostgreSQL settings before configuring the backend.")
        url = ("postgresql+psycopg://" + quote(values["HOSPITAL_DB_USER"], safe="") + ":" +
               quote(values["HOSPITAL_DB_PASSWORD"], safe="") + "@hospital-postgres:5432/" +
               quote(values["POSTGRES_DB"], safe=""))
        descriptor = os.open(backend, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as output:
            output.write("HOSPITAL_DATABASE_URL=" + url + "\n")
    return postgres, backend


if __name__ == "__main__":
    try:
        paths = configure(Path(__file__).resolve().parents[1])
    except (OSError, ValueError):
        raise SystemExit("Hospital database configuration failed. Check the existing settings; no credentials are printed.") from None
    for path in paths:
        print(f"Ready: {path.name}")
    print("Existing credential files were kept. Start the application with docker compose up -d --build.")
