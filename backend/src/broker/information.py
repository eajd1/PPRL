"""Hospital-scoped information requests; only encrypted responses pass the broker."""
import uuid
from datetime import datetime, timezone

from fastapi import Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select

from .auth import hospital_identity
from . import response_contracts as contract
from .models import HospitalRecord, InformationRecipient, InformationRequest, Membership
from ..envelope_schema import SignedEnvelope


class InformationSearch(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    patient_id: str = Field(min_length=1, max_length=200)


class InformationEnvelope(BaseModel):
    model_config = ConfigDict(extra="forbid")
    algorithm: str = Field(pattern=r"^RSA-OAEP-256\+A256GCM$")
    encrypted_key: str = Field(min_length=1, max_length=1024)
    nonce: str = Field(min_length=1, max_length=64)
    ciphertext: str = Field(min_length=1, max_length=200000)


class CreatedRequest(BaseModel):
    id: uuid.UUID
    recipient_count: int


class ExchangeStatus(BaseModel):
    status: str


def register_routes(app, sessions, pending_notes, pending_lock):
    def recipient_view(recipient):
        return {"site_id": recipient.site_id, "status": "declined" if recipient.declined_at else
                "received" if recipient.responded_at else "waiting"}

    def outgoing_view(db, request):
        recipients = db.scalars(select(InformationRecipient).where(
            InformationRecipient.request_id == request.id).order_by(InformationRecipient.site_id))
        return {"id": request.id, "patient_id": request.requester_patient_id,
                "created_at": request.created_at, "recipients": [recipient_view(r) for r in recipients]}

    def recipient_row(db, rid, site, lock=False):
        query = select(InformationRecipient).where(InformationRecipient.request_id == rid,
                                                    InformationRecipient.site_id == site)
        recipient = db.scalar(query.with_for_update() if lock else query)
        if recipient is None:
            raise HTTPException(404, "Request not found")
        return recipient

    @app.post("/api/v1/information-requests/links", responses={200: {"model": contract.Links}})
    def links(body: InformationSearch, site: str = Depends(hospital_identity)):
        with sessions() as db:
            record = db.scalar(select(HospitalRecord).where(HospitalRecord.site_id == site,
                                                            HospitalRecord.local_patient_id == body.patient_id))
            membership = db.get(Membership, record.id) if record else None
            hospitals = sorted(db.scalars(select(Membership.site_id).where(
                Membership.patient_id == membership.patient_id, Membership.site_id != site)).all()) if membership else []
            latest = db.scalar(select(InformationRequest).where(InformationRequest.requester_site == site,
                InformationRequest.requester_patient_id == body.patient_id).order_by(
                InformationRequest.created_at.desc(), InformationRequest.id).limit(1))
            return {"patient_id": body.patient_id, "status": "not_submitted" if record is None else
                    "awaiting_linkage" if membership is None else "linked" if hospitals else "no_linked_hospitals",
                    "linked_hospitals": hospitals, "latest_request": outgoing_view(db, latest) if latest else None}

    @app.post("/api/v1/information-requests", status_code=201, response_model=CreatedRequest)
    def create(body: InformationSearch, site: str = Depends(hospital_identity)):
        with sessions.begin() as db:
            patient = db.scalar(select(Membership.patient_id).join(HospitalRecord, Membership.record_id == HospitalRecord.id)
                .where(HospitalRecord.site_id == site, HospitalRecord.local_patient_id == body.patient_id))
            if patient is None:
                raise HTTPException(404, "No linked patient record found for this hospital")
            matches = db.scalars(select(HospitalRecord).join(Membership, Membership.record_id == HospitalRecord.id)
                .where(Membership.patient_id == patient, HospitalRecord.site_id != site)).all()
            request = InformationRequest(requester_site=site, requester_patient_id=body.patient_id)
            db.add(request)
            db.flush()
            for record in matches:
                db.add(InformationRecipient(request_id=request.id, site_id=record.site_id, local_patient_id=record.local_patient_id))
            # Separate requests for the same patient remain separate history entries.
            return {"id": request.id, "recipient_count": len(matches)}

    @app.get("/api/v1/information-requests", responses={200: {"model": contract.InformationListing}})
    def listing(incoming_offset: int = Query(0, ge=0), outgoing_offset: int = Query(0, ge=0),
                limit: int = Query(10, ge=1, le=50), incoming_history: bool = Query(False),
                site: str = Depends(hospital_identity)):
        with sessions() as db:
            outgoing_query = select(InformationRequest).where(InformationRequest.requester_site == site)
            incoming_query = select(InformationRecipient, InformationRequest).join(
                InformationRequest, InformationRequest.id == InformationRecipient.request_id).where(
                InformationRecipient.site_id == site)
            if not incoming_history:
                incoming_query = incoming_query.where(InformationRecipient.responded_at.is_(None),
                                                       InformationRecipient.declined_at.is_(None))
            outgoing_total = db.scalar(select(func.count()).select_from(outgoing_query.subquery()))
            incoming_total = db.scalar(select(func.count()).select_from(incoming_query.subquery()))
            outgoing = [outgoing_view(db, req) for req in db.scalars(outgoing_query.order_by(
                InformationRequest.created_at.desc(), InformationRequest.id).offset(outgoing_offset).limit(limit))]
            incoming = [{"id": r.request_id, "patient_id": r.local_patient_id,
                         "requester_site": req.requester_site, "created_at": req.created_at,
                         "status": recipient_view(r)["status"]}
                for r, req in db.execute(incoming_query.order_by(InformationRequest.created_at.desc(),
                    InformationRequest.id).offset(incoming_offset).limit(limit))]
            deliveries = []
            with pending_lock:
                # Deliver responses independently of the page being viewed, in bounded batches.
                pending_ids = list({uuid.UUID(key[0]) for key in pending_notes})
                if pending_ids:
                    rows = db.execute(select(InformationRecipient, InformationRequest).join(
                        InformationRequest, InformationRequest.id == InformationRecipient.request_id).where(
                        InformationRequest.requester_site == site, InformationRequest.id.in_(pending_ids),
                        InformationRecipient.responded_at.is_(None), InformationRecipient.declined_at.is_(None))
                        .order_by(InformationRequest.created_at, InformationRequest.id))
                    for r, req in rows:
                        envelope = pending_notes.get((str(req.id), r.site_id))
                        if envelope:
                            deliveries.append({"request_id": str(req.id), "site_id": r.site_id,
                                               "patient_id": req.requester_patient_id, **envelope})
                        if len(deliveries) == 20:
                            break
            return {"outgoing": outgoing, "incoming": incoming, "deliveries": deliveries,
                    "incoming_total": incoming_total, "outgoing_total": outgoing_total,
                    "incoming_offset": incoming_offset, "outgoing_offset": outgoing_offset, "limit": limit}

    @app.get("/api/v1/information-requests/{request_id}",
             responses={200: {"model": contract.IncomingDetail | contract.OutgoingDetail}})
    def detail(request_id: uuid.UUID, site: str = Depends(hospital_identity)):
        with sessions() as db:
            req = db.get(InformationRequest, request_id)
            if req is None:
                raise HTTPException(404, "Request not found")
            if req.requester_site == site:
                return {**outgoing_view(db, req), "direction": "outgoing"}
            recipient = recipient_row(db, request_id, site)
            with pending_lock:
                sending = (str(request_id), site) in pending_notes
            return {"id": req.id, "patient_id": recipient.local_patient_id, "requester_site": req.requester_site,
                    "created_at": req.created_at, "direction": "incoming",
                    "status": "sending" if sending else recipient_view(recipient)["status"]}

    @app.post("/api/v1/information-requests/{request_id}/response", response_model=ExchangeStatus)
    def response(request_id: uuid.UUID, body: InformationEnvelope | SignedEnvelope, site: str = Depends(hospital_identity)):
        with sessions.begin() as db:
            recipient = recipient_row(db, request_id, site, True)
            if isinstance(body, SignedEnvelope):
                request = db.get(InformationRequest, request_id)
                if request is None or (body.request_id, body.sender_site, body.recipient_site) != (
                        str(request_id), site, request.requester_site):
                    raise HTTPException(403, "Envelope identity does not match the request")
            if recipient.declined_at:
                raise HTTPException(409, "Request was declined")
            if recipient.responded_at:
                return {"status": "received"}
            with pending_lock:
                key, envelope = (str(request_id), site), body.model_dump()
                if key in pending_notes and pending_notes[key] != envelope:
                    raise HTTPException(409, "A response is already pending")
                pending_notes[key] = envelope
            return {"status": "pending"}

    @app.post("/api/v1/information-requests/{request_id}/decline", response_model=ExchangeStatus)
    def decline(request_id: uuid.UUID, site: str = Depends(hospital_identity)):
        with sessions.begin() as db:
            recipient = recipient_row(db, request_id, site, True)
            with pending_lock:
                if recipient.responded_at or (str(request_id), site) in pending_notes:
                    raise HTTPException(409, "A response has already been sent")
                recipient.declined_at = recipient.declined_at or datetime.now(timezone.utc)
            return {"status": "declined"}

    @app.post("/api/v1/information-requests/{request_id}/ack/{responding_site}", response_model=ExchangeStatus)
    def acknowledge(request_id: uuid.UUID, responding_site: str, site: str = Depends(hospital_identity)):
        with sessions.begin() as db:
            req = db.get(InformationRequest, request_id)
            if req is None or req.requester_site != site:
                raise HTTPException(404, "Request not found")
            recipient = recipient_row(db, request_id, responding_site, True)
            if recipient.declined_at:
                raise HTTPException(409, "Request was declined")
            with pending_lock:
                key = (str(request_id), responding_site)
                if not recipient.responded_at and key not in pending_notes:
                    raise HTTPException(409, "Response is not available")
                recipient.responded_at = recipient.responded_at or datetime.now(timezone.utc)
                pending_notes.pop(key, None)
            return {"status": "received"}
