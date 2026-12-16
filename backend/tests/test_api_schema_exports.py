import json
import importlib.util
import re
from pathlib import Path

from app.main import app as adapter
from src.broker.api import create_app
from src.broker.config import Settings, credential_hash


def test_exported_paths_match_implemented_routes():
    root = Path(__file__).resolve().parents[2]
    adapter_schema = json.loads((root / "docs/adapter-openapi.json").read_text(encoding="utf-8"))
    broker_schema = json.loads((root / "docs/broker-openapi.json").read_text(encoding="utf-8"))
    settings = Settings(database_url="postgresql+psycopg://placeholder:placeholder@localhost/pprl_test",
                        admin_hash=credential_hash("schema-admin"), hospitals={}, certificate_registry=True)
    broker = create_app(settings, start_worker=False)
    assert set(adapter_schema["paths"]) == set(adapter.openapi()["paths"])
    assert set(broker_schema["paths"]) == set(broker.openapi()["paths"])
    for saved, actual in ((adapter_schema, adapter.openapi()), (broker_schema, broker.openapi())):
        for path, operations in actual["paths"].items():
            assert set(saved["paths"][path]) == set(operations)
            for method, operation in operations.items():
                assert saved["paths"][path][method].get("parameters") == operation.get("parameters")
                assert saved["paths"][path][method].get("requestBody") == operation.get("requestBody")
                assert saved["paths"][path][method].get("responses") == operation.get("responses")
        assert saved["components"]["schemas"] == actual["components"]["schemas"]
    assert adapter_schema["security"] == [{"AdapterBearer": []}]
    assert broker.docs_url is None and broker.openapi_url is None
    paths = adapter_schema["paths"]
    assert set(paths["/api/jobs/{job_id}/download"]["get"]["responses"]["200"]["content"]) == {"application/zip"}
    assert set(paths["/api/jobs/{job_id}/files/{file_id}/download/{kind}"]["get"]["responses"]["200"]["content"]) == {"text/csv", "application/json"}
    # JSON artifacts are arbitrary cleaning/token reports. Every structured
    # JSON API response should otherwise name its documented schema.
    artifact = "/api/jobs/{job_id}/files/{file_id}/download/{kind}"
    for schema in (adapter_schema, broker_schema):
        for path, operations in schema["paths"].items():
            if path == artifact:
                continue
            for operation in operations.values():
                for status, response in operation["responses"].items():
                    content = response.get("content", {}).get("application/json")
                    if status.startswith("2") and content is not None:
                        assert content.get("schema"), (path, status)


def test_internal_documentation_includes_every_exported_path():
    root = Path(__file__).resolve().parents[2]
    documentation = (root / "docs/INTERNAL_API_DOCUMENTATION.md").read_text(encoding="utf-8")
    for name in ("adapter", "broker"):
        schema = json.loads((root / f"docs/{name}-openapi.json").read_text(encoding="utf-8"))
        missing = [f"{method.upper()} {path}" for path, methods in schema["paths"].items()
                   for method in methods
                   if not re.search(rf"\b{method.upper()}\s+`?{re.escape(path)}", documentation)]
        assert not missing, f"{name} operations missing from internal documentation: {missing}"


def test_operation_example_index_matches_exported_schemas():
    root = Path(__file__).resolve().parents[2]
    module_spec = importlib.util.spec_from_file_location("export_api_examples", root / "scripts/export_api_examples.py")
    module = importlib.util.module_from_spec(module_spec)
    module_spec.loader.exec_module(module)
    document = (root / "docs/INTERNAL_API_DOCUMENTATION.md").read_text(encoding="utf-8")
    actual = module.START + document.split(module.START, 1)[1].split(module.END, 1)[0] + module.END
    assert actual == module.generate()
    for name in ("adapter", "broker"):
        schema = json.loads((root / f"docs/{name}-openapi.json").read_text(encoding="utf-8"))
        section = actual.split(f"### {name.capitalize()} example index", 1)[1]
        if name == "adapter":
            section = section.split("### Broker example index", 1)[0]
        for path, operations in schema["paths"].items():
            for method in operations:
                assert f"**{method.upper()} `{path}`**" in section
    assert "work in progress" not in document.lower()
