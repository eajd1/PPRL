"""Refresh the operation example index in the internal API reference.

The static examples illustrate schemas; cryptographic values are deliberately
placeholders and must be produced by a configured adapter or CA operator.
"""
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOCUMENT = ROOT / "docs" / "INTERNAL_API_DOCUMENTATION.md"
START = "<!-- BEGIN GENERATED OPERATION EXAMPLES -->"
END = "<!-- END GENERATED OPERATION EXAMPLES -->"
UUID = "2e8b06e1-5fe4-462f-b672-9782eed58d86"
HEX = "a" * 64

VALUES = {
    "id": "1", "hospital_id": "1", "site_id": "1", "sender_site": "2",
    "recipient_site": "1", "requester_site": "1", "site": "1", "purpose": "encryption",
    "local_patient_id": "SYN-001", "patient_id": "SYN-001", "patientID": "SYN-001",
    "hospitalID": "hospital1", "first_name": "Alice", "last_name": "Example",
    "name": "Synthetic hospital", "credential_hash": HEX, "fingerprint": HEX,
    "key_id": HEX, "sender_signing_key_id": HEX, "recipient_encryption_key_id": HEX,
    "revision": HEX, "message_id": "a" * 32, "request_id": UUID,
    "note": "Synthetic note", "status": "pending", "direction": "outgoing",
    "job_id": "a" * 32, "file_id": "001", "filename": "synthetic.csv",
    "token_version": "v7", "hospital_database": "connected", "details_status": "awaiting_review",
    "broker": "connected",
    "version": "pprl-signed-envelope-v1", "encryption_algorithm": "RSA-OAEP-256+A256GCM",
    "algorithm": "RSA-OAEP-256+A256GCM", "signature_algorithm": "RSA-PSS-SHA256",
    "certificate_pem": "<PEM certificate>", "nonce": "<base64 nonce>",
    "encrypted_key": "<base64 wrapped key>", "ciphertext": "<base64 ciphertext>",
    "signature": "<base64 signature>", "token": HEX, "created_at": "2026-01-01T00:00:00Z",
}
PATH_VALUES = {"job_id": "a" * 32, "file_id": "001", "kind": "tokens",
               "history_id": "b" * 32, "request_id": UUID, "certificate_id": UUID,
               "site": "1", "purpose": "encryption", "responding_site": "2",
               "sid": UUID, "rid": UUID, "pid": UUID}
HEADER_VALUES = {"idempotency-key": "synthetic-submission-1", "x-submission-digest": "<SHA-256 of full token array>",
                 "x-record-index": "0", "x-token-index": "1", "x-token-count": "11",
                 "x-original-filename": "synthetic.csv", "x-token-version": "v7",
                 "x-key-id": "<configured key ID>", "x-method": "hmac_sha256"}


def sample(spec, schema, name="", depth=0):
    if depth > 8:
        return "<value>"
    if "$ref" in schema:
        return sample(spec, spec["components"]["schemas"][schema["$ref"].split("/")[-1]], name, depth + 1)
    if "anyOf" in schema or "oneOf" in schema:
        choices = schema.get("anyOf", schema.get("oneOf"))
        nonnull = [item for item in choices if item.get("type") != "null"]
        if len(nonnull) < len(choices):
            return None
        # The secured signed format is preferred when demonstrating envelope input.
        chosen = next((item for item in nonnull if item.get("$ref", "").endswith("/SignedEnvelope")), nonnull[0])
        return sample(spec, chosen, name, depth + 1)
    if schema.get("type") == "object" or "properties" in schema:
        return {key: sample(spec, value, key, depth + 1)
                for key, value in schema.get("properties", {}).items() if key in schema.get("required", [])}
    if schema.get("type") == "array":
        if name == "files":
            return [sample(spec, schema.get("items", {}), depth=depth + 1)]
        return []
    if schema.get("type") == "integer":
        if name == "limit":
            return 20
        if name == "max_files":
            return 20
        if name == "max_file_bytes":
            return 10 * 1024 * 1024
        return schema.get("default", schema.get("minimum", 0))
    if schema.get("type") == "number":
        return 0
    if schema.get("type") == "boolean":
        return True
    if schema.get("format") == "uuid":
        return UUID
    if schema.get("format") == "date-time":
        if name == "expires_at":
            return "2027-01-01T00:00:00Z"
        return "2026-01-01T00:00:00Z"
    if "enum" in schema:
        return schema["enum"][0]
    return VALUES.get(name, schema.get("default", f"<{name or 'value'}>"))


def body_example(spec, operation):
    content = operation.get("requestBody", {}).get("content", {})
    if "multipart/form-data" in content:
        return "multipart `files=@synthetic.csv`" if spec["info"]["title"] != "PPRL Broker" else "multipart `file=@tokens.csv`"
    if "application/json" not in content:
        return "none"
    schema = content["application/json"]["schema"]
    value = sample(spec, schema)
    ref = schema.get("$ref", "").split("/")[-1]
    if ref == "ResolutionRequest":
        value["decisions"] = [{"local_patient_id": "SYN-001", "field": "first_name", "value": "alice"}]
    if ref == "PatientInformationSelection":
        value["note"] = "Synthetic note"
    return "`" + json.dumps(value, ensure_ascii=False, separators=(",", ":")) + "`"


def response_example(spec, operation, path):
    responses = operation["responses"]
    code = next((key for key in responses if key.startswith("2")), None)
    if not code:
        return "See response schema"
    content = responses[code].get("content", {})
    if "application/json" in content and content["application/json"].get("schema"):
        value = sample(spec, content["application/json"]["schema"])
        if isinstance(value, dict):
            if path == "/api/health":
                value["status"] = "ok"
            elif path.endswith("/decline"):
                value["status"] = "declined"
            elif "/ack/" in path:
                value["status"] = "received"
            elif path.endswith("/disable"):
                value["status"] = "disabled"
            elif path.endswith("/enable") or path == "/api/v1/admin/hospitals":
                if "status" in value:
                    value["status"] = "active"
            elif path.endswith("/revoke"):
                value["status"] = "revoked"
            elif "job_id" in value:
                value["status"] = "processing" if path.endswith("/consolidation-resolutions") else "queued"
                for item in value["files"]:
                    item["status"] = value["status"]
                    if path == "/api/patients":
                        item["filename"] = "hospital1.csv"
            elif path.endswith("/broker-submission"):
                value["status"] = "accepted"
            elif path.endswith("/links"):
                value["status"] = "no_linked_hospitals"
            elif path == "/api/v1/submissions/records":
                value.update(status="receiving", received_count=1, expected_count=11)
            elif path.startswith("/api/v1/submissions") and "status" in value:
                value["status"] = "queued"
            elif path.startswith("/api/v1/admin/submissions/") and "status" in value:
                value["status"] = "queued"
            elif path.startswith("/api/v1/admin/reviews/") and "status" in value:
                value["status"] = "open"
            elif ("application-certificates" in path or path.startswith("/api/v1/certificates/")
                  or path.endswith("/certificates")) and "status" in value:
                value["status"] = "active"
            if path.endswith("/consolidation-conflicts"):
                value.update(status="awaiting_review", patients=[], total=1, offset=20)
            if path.endswith("/broker-results"):
                value["delivery"]["status"] = "not_sent"
            if path == "/api/information-requests/{request_id}":
                value["id"] = UUID
                value["recipients"] = []
            if path == "/api/information-responses/{history_id}":
                value.update(id="b" * 32, direction="received", status="received", peer_site="2",
                             sender_authentication="signed_verified", payload={"note": "Synthetic note"})
            if path == "/api/v1/information-requests/{request_id}":
                value["direction"] = "incoming"
                value["status"] = "waiting"
            if path in {"/api/information-requests", "/api/v1/information-requests", "/api/information-responses"} and "limit" in value:
                value["limit"] = 10
            if path in {"/api/v1/admin/hospitals", "/api/v1/admin/registry-audit"} and "limit" in value:
                value["limit"] = 50
            if path == "/api/information-requests/{request_id}/preview":
                value["request"] = {"id": UUID, "patient_id": "SYN-001", "requester_site": "2",
                                    "created_at": "2026-01-01T00:00:00Z", "direction": "incoming", "status": "waiting"}
        return f"{code} `" + json.dumps(value, ensure_ascii=False, separators=(",", ":")) + "`"
    if path.endswith("/download/{kind}"):
        return f"{code} text/csv"
    return f"{code} " + "/".join(content or {"binary response": {}})


def generate():
    lines = [START, "## Operation examples", "",
             "These synthetic examples illustrate the request and success-response shapes for every exported operation.",
             "Values in angle brackets, PEM certificates, cryptographic fields, IDs, timestamps and key IDs are illustrative;",
             "substitute actual values obtained from the appropriate previous operation. Do not submit placeholder", 
             "certificates, signatures or ciphertext. For secured exchanges the adapter constructs the envelope.",
             "The detailed tables above define caller, scope, parameter bounds, errors and retry behavior.",
             "Include the adapter bearer token for adapter calls, mTLS plus the hospital bearer token for broker",
             "hospital calls, and the administrator bearer token on the operator listener for administrator calls.",
             "Broker `GET /api/health` is a health probe. JSON bodies require `Content-Type: application/json`.", ""]
    for component in ("adapter", "broker"):
        spec = json.loads((ROOT / "docs" / f"{component}-openapi.json").read_text(encoding="utf-8"))
        lines += [f"### {component.capitalize()} example index", ""]
        for path, operations in spec["paths"].items():
            for method, operation in operations.items():
                url = re.sub(r"\{([^}]+)\}", lambda m: PATH_VALUES.get(m.group(1), f"<{m.group(1)}>"), path)
                if path.endswith("/consolidation-conflicts"):
                    url += "?offset=20"
                headers = [p for p in operation.get("parameters", []) if p["in"] == "header" and p.get("required")]
                lines += [f"**{method.upper()} `{path}`**", "",
                          f"- Request: `{method.upper()} {url}`; body: {body_example(spec, operation)}."]
                if headers:
                    sample_headers = ", ".join(f"`{p['name']}: {HEADER_VALUES.get(p['name'].lower(), '<value>')}`" for p in headers)
                    lines.append(f"- Additional required headers: {sample_headers}.")
                lines += [f"- Example success: {response_example(spec, operation, path)}.", ""]
    lines += [END]
    return "\n".join(lines)


def main():
    text = DOCUMENT.read_text(encoding="utf-8")
    generated = generate()
    if START in text and END in text:
        before, rest = text.split(START, 1)
        _, after = rest.split(END, 1)
        updated = before + generated + after
    else:
        updated = text.rstrip() + "\n\n" + generated + "\n"
    if "--check" in sys.argv:
        if text != updated:
            raise SystemExit("API example index is out of date; run scripts/export_api_examples.py")
    else:
        DOCUMENT.write_text(updated, encoding="utf-8")


if __name__ == "__main__":
    main()
