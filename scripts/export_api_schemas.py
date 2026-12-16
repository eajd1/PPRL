"""Export static OpenAPI schemas from the implemented APIs without starting them."""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.main import app as adapter_app
from src.broker.api import create_app
from src.broker.config import Settings, credential_hash


def main():
    adapter = adapter_app.openapi()
    adapter["info"]["description"] = (
        "Static schema for the authenticated hospital adapter entry point. "
        "Every operation requires the hospital's local bearer token. "
        "The deployed adapter does not expose interactive documentation."
    )
    adapter.setdefault("components", {}).setdefault("securitySchemes", {})["AdapterBearer"] = {
        "type": "http", "scheme": "bearer", "description": "Hospital-local adapter credential"}
    adapter["security"] = [{"AdapterBearer": []}]
    read_posts = {"/api/patients/lookup", "/api/information-requests/links"}
    for path, operations in adapter["paths"].items():
        for method, operation in operations.items():
            operation["x-pprl-required-permission"] = (
                "read" if method in {"get", "head"} or (method == "post" and path in read_posts)
                else "write")

    settings = Settings(database_url="postgresql+psycopg://placeholder:placeholder@localhost/pprl_test",
        admin_hash=credential_hash("schema-admin"), hospitals={}, certificate_registry=True)
    broker = create_app(settings, start_worker=False).openapi()
    broker["info"]["description"] = (
        "Restricted broker API; hospital operations additionally require Nginx-verified mTLS and "
        "an active registry certificate. Administrator operations require the operator proxy. "
        "The deployment does not expose interactive documentation."
    )
    for name, schema in (("adapter-openapi.json", adapter), ("broker-openapi.json", broker)):
        path = ROOT / "docs" / name
        path.write_text(json.dumps(schema, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"Wrote {path.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
