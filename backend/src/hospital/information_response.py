"""Build an approved response from hospital storage, never from browser-supplied data."""
import json
from fastapi import HTTPException
from .cleaning import LINKAGE_COLUMNS
from .information_crypto import MAX_RESPONSE_BYTES
from src.information_scope import RequestedDetails, clinical_category

SCHEMA = "pprl-patient-response-v1"
PRIVATE_FIELDS = set(LINKAGE_COLUMNS) | {"hospital_id", "local_patient_id"}


def request_scope(requested_details):
    if requested_details is None:
        return None
    try:
        return RequestedDetails.model_validate(requested_details).model_dump()
    except ValueError:
        raise HTTPException(503, 'Requested-detail metadata is invalid. Contact the requesting hospital.') from None


def clinical_fields(visit, requested_details=None):
    selected = None if requested_details is None else set(requested_details['clinical_fields'])
    return {key: value for key, value in visit.items() if key not in PRIVATE_FIELDS
            and (selected is None or clinical_category(key) in selected)}


def preview(patient, requested_details=None):
    scope = request_scope(requested_details)
    details = patient['details']
    if details is not None and scope is not None:
        details = {key: value for key, value in details.items() if key in scope['fields']}
    return {"hospital_id": patient["hospital_id"], "local_patient_id": patient["local_patient_id"],
            "details": details, "revision": patient["revision"], "requested_details": scope,
            "details_status": patient["details_status"], "visit_total": patient["visit_total"], "offset": patient["offset"],
            "visits": [{"id": vid, "fields": clinical_fields(row, scope)}
                       for vid, row in zip(patient["visit_ids"], patient["visits"])]}


def build_response(patient, fields, visit_ids, revision, note, request_id, sender_site, requester_site, prepared_at,
                   requested_details=None):
    scope = request_scope(requested_details)
    if scope is not None:
        if not set(fields) <= set(scope['fields']):
            raise HTTPException(422, 'Only requested personal fields can be shared')
        if visit_ids and not scope['clinical_fields']:
            raise HTTPException(422, 'Clinical visits were not requested')
        if note and 'note' not in scope['clinical_fields']:
            raise HTTPException(422, 'An additional note was not requested')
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
    visits = [clinical_fields(available[vid], scope) for vid in visit_ids]
    if scope is not None and any(not any(value.strip() for value in row.values()) for row in visits):
        raise HTTPException(422, 'A selected visit has no populated requested details. Choose another visit or decline.')
    payload = {"schema": SCHEMA, "request_id": str(request_id), "sender_site": sender_site,
               "requester_site": requester_site, "prepared_at": prepared_at,
               "details": {field: patient["details"][field] for field in fields},
               "visits": visits, "note": note}
    if scope is not None:
        payload['requested_details'] = scope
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
    if 'requested_details' in payload:
        scope = RequestedDetails.model_validate(payload['requested_details']).model_dump()
        validate_payload_scope(payload, scope)
    return {"payload": payload}


def validate_payload_scope(payload, scope):
    if (not set(payload.get('details', {})) <= set(scope['fields'])
            or (payload.get('note') and 'note' not in scope['clinical_fields'])
            or any(clinical_fields(row, scope) != row for row in payload.get('visits', []))):
        raise ValueError('Response contains details outside the requested selection')


def check_received_scope(content, requested_details):
    """Check the broker's original request, including responses from older senders."""
    if requested_details is None:
        return content
    scope = RequestedDetails.model_validate(requested_details).model_dump()
    payload = content.get('payload', {'details': {}, 'visits': [], 'note': content.get('note', '')})
    if payload.get('requested_details') is not None and RequestedDetails.model_validate(
            payload['requested_details']).model_dump() != scope:
        raise ValueError('Response request selection does not match the original request')
    validate_payload_scope(payload, scope)
    return {'payload': {**payload, 'requested_details': scope}}
