"""Authenticated entry point for a single-hospital adapter deployment."""
import hmac
import hashlib
import json
import os
from pathlib import Path

from fastapi.responses import JSONResponse
credential_path = os.environ.get("PPRL_ADAPTER_TOKEN_FILE")
credentials_path = os.environ.get("PPRL_ADAPTER_CREDENTIALS_FILE")
site = os.environ.get("HOSPITAL_ID", "")
if not (credential_path or credentials_path) or not site.isascii() or not site.isdigit():
    raise RuntimeError("An adapter credential file and numeric HOSPITAL_ID are required")
if credential_path and credentials_path:
    raise RuntimeError("Configure one adapter credential mechanism")
os.environ["PPRL_ENFORCE_HOSPITAL_ID"] = site
os.environ.setdefault("PPRL_E2EE_MODE", "secured")
if os.environ["PPRL_E2EE_MODE"] not in {"secured", "legacy"}:
    raise RuntimeError("PPRL_E2EE_MODE must be secured or legacy")
from app.main import app
if credential_path:
    credential = Path(credential_path).read_text(encoding="utf-8").strip()
    if len(credential) < 32 or not credential.isascii() or any(c.isspace() for c in credential):
        raise RuntimeError("Adapter bearer token must be at least 32 ASCII non-whitespace characters")
    credentials = [(hashlib.sha256(credential.encode("ascii")).hexdigest(), frozenset({"read", "write"}))]
else:
    try:
        entries = json.loads(Path(credentials_path).read_text(encoding="utf-8"))
        if not isinstance(entries, list) or not entries:
            raise ValueError
        credentials = []
        for entry in entries:
            digest = entry["sha256"]
            scopes = entry["scopes"]
            if (not isinstance(digest, str) or len(digest) != 64 or
                any(c not in "0123456789abcdef" for c in digest) or
                not isinstance(scopes, list) or not scopes or
                any(scope not in {"read", "write"} for scope in scopes)):
                raise ValueError
            credentials.append((digest, frozenset(scopes)))
        if len({digest for digest, _ in credentials}) != len(credentials):
            raise ValueError
    except (OSError, ValueError, TypeError, KeyError):
        raise RuntimeError("Invalid adapter credentials configuration") from None

app.docs_url = None
app.redoc_url = None
app.openapi_url = None
app.router.routes[:] = [route for route in app.router.routes
                        if getattr(route, "path", None) not in {"/docs", "/redoc", "/openapi.json", "/docs/oauth2-redirect"}]


@app.middleware("http")
async def authenticate_adapter(request, call_next):
    header = request.headers.get("authorization", "")
    scheme, _, value = header.partition(" ")
    digest = hashlib.sha256(value.encode("utf-8")).hexdigest()
    scopes = next((permissions for stored, permissions in credentials
                   if hmac.compare_digest(digest, stored)), None) if scheme.lower() == "bearer" else None
    if scopes is None:
        return JSONResponse({"detail": "Adapter authentication required"}, status_code=401,
                            headers={"WWW-Authenticate": "Bearer", "Cache-Control": "no-store"})
    read_posts = {"/api/patients/lookup", "/api/information-requests/links"}
    permission = "read" if request.method in {"GET", "HEAD"} or (request.method == "POST" and request.url.path in read_posts) else "write"
    if permission not in scopes:
        return JSONResponse({"detail": "Adapter permission denied"}, status_code=403,
                            headers={"Cache-Control": "no-store"})
    return await call_next(request)
