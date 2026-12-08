"""Build an approved response from hospital storage, never from browser-supplied data."""
import json
from fastapi import HTTPException
from .cleaning import LINKAGE_COLUMNS
from .information_crypto import MAX_RESPONSE_BYTES

SCHEMA = "pprl-patient-response-v1"
PRIVATE_FIELDS = set(LINKAGE_COLUMNS) | {"hospital_id", "local_patient_id"}


def clinical_fields(visit):
    return {key: value for key, value in visit.items() if key not in PRIVATE_FIELDS}


def preview(patient):
    return {"hospital_id": patient["hospital_id"], "local_patient_id": patient["local_patient_id"],
            "details": patient["details"], "revision": patient["revision"],
            "details_status": patient["details_status"], "visit_total": patient["visit_total"], "offset": patient["offset"],
            "visits": [{"id": vid, "fields": clinical_fields(row)}
                       for vid, row in zip(patient["visit_ids"], patient["visits"])]}


def build_response(patient, fields, visit_ids, revision, note, request_id, sender_site, requester_site, prepared_at):
    if patient["revision"] != revision:
        raise HTTPException(409, "Patient details changed. Reopen the review before sending")
    if len(set(fields)) != len(fields) or not set(fields) <= set(LINKAGE_COLUMNS):
        raise HTTPException(422, "Invalid personal detail selection")
    if fields and patient["details"] is None:
        raise HTTPException(409, "Personal details are awaiting local confirmation")
    available = dict(zip(patient["visit_ids"], patient["visits"]))
    if len(set(visit_ids)) != len(visit_ids) or not set(visit_ids) <= set(available):
        raise HTTPException(422, "Invalid visit selection")
    if not fields and not visit_ids and not note:
        raise HTTPException(422, "Select information or add a note before sending")
    payload = {"schema": SCHEMA, "request_id": str(request_id), "sender_site": sender_site,
               "requester_site": requester_site, "prepared_at": prepared_at,
               "details": {field: patient["details"][field] for field in fields},
               "visits": [clinical_fields(available[vid]) for vid in visit_ids], "note": note}
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    if len(encoded.encode("utf-8")) > MAX_RESPONSE_BYTES:
        raise HTTPException(422, "Selected information is too large. Select fewer visits")
    return encoded


def decode_response(text, request_id, sender_site, requester_site):
    try:
        payload = json.loads(text)
    except ValueError:
        return {"note": text}
    if not isinstance(payload, dict) or payload.get("schema") != SCHEMA:
        return {"note": text}
    if (payload.get("request_id"), payload.get("sender_site"), payload.get("requester_site")) != (
            str(request_id), str(sender_site), str(requester_site)):
        raise ValueError("Response identity mismatch")
    if not isinstance(payload.get("details"), dict) or not isinstance(payload.get("visits"), list):
        raise ValueError("Invalid patient response")
    if (not set(payload["details"]) <= set(LINKAGE_COLUMNS)
            or any(not isinstance(v, str) for v in payload["details"].values())
            or not isinstance(payload.get("note"), str)
            or not isinstance(payload.get("prepared_at"), str)
            or any(not isinstance(row, dict) or set(row) & PRIVATE_FIELDS
                   or any(not isinstance(v, str) for v in row.values()) for row in payload["visits"])):
        raise ValueError("Invalid selected patient fields")
    return {"payload": payload}
