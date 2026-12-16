"""Broker API and dashboard host. Every data route requires a scoped credential."""
import hashlib
import re
import threading
import uuid
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from contextlib import asynccontextmanager
from pathlib import Path
from datetime import datetime, timezone
from pydantic import BaseModel, ConfigDict, Field

from fastapi import Depends, FastAPI, File, Header, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import String, cast, func, select, text
from sqlalchemy.dialects.postgresql import insert

from .auth import administrator, hospital_identity
from .config import Settings
from .models import (ApplicationCertificate, Assessment, AuditEvent, GlobalPatient, Hospital, HospitalCertificate, HospitalRecord, RegistryAuditEvent,
                     Membership, RecordVersion, ReviewCase, Submission, InformationRequest, InformationRecipient)
from .storage import connect
from .validation import ValidationError, validate_csv
from .worker import run_worker
from .record_transport import TokenRecord, accept_record
from . import response_contracts as contract
from ..certificate_profiles import validate_profile, ENCRYPTION_EKU, SIGNING_EKU


def submission_view(s):
    return {key: getattr(s, key) for key in ("id", "site_id", "received_at", "completed_at", "status",
                                           "row_count", "duplicate_count", "error")}


def record_view(r):
    return {k: getattr(r, k) for k in ("id", "site_id", "local_patient_id", "status", "first_received_at",
                                      "latest_received_at", "content_changed_at")}


def assessment_view(a):
    return {"candidate_patient_id": a.candidate_patient_id, "candidate_record_id": a.candidate_record_id,
            "score": a.score, "evidence": a.evidence, "scoring_version": a.scoring_version}


def page(db, query, offset, limit, serializer):
    total = db.scalar(select(func.count()).select_from(query.order_by(None).subquery()))
    return {"items": [serializer(x) for x in db.scalars(query.offset(offset).limit(limit))],
            "total": total, "offset": offset, "limit": limit}


def create_app(settings=None, start_worker=True):
    settings = settings or Settings()
    settings.validate()
    engine, sessions = connect(settings)

    @asynccontextmanager
    async def lifespan(app):
        with sessions.begin() as db:
            existing = list(db.scalars(select(Hospital)))
            if not settings.certificate_registry:
                for h in existing:
                    h.enabled = h.id in settings.hospitals
                for site, hashed in settings.hospitals.items():
                    db.execute(insert(Hospital).values(id=site, credential_hash=hashed, enabled=True)
                               .on_conflict_do_update(index_elements=[Hospital.id], set_={"credential_hash": hashed, "enabled": True}))
        stop = threading.Event()
        worker = threading.Thread(target=run_worker, args=(sessions, stop), daemon=True, name="broker-matcher")
        if start_worker:
            worker.start()
        yield
        stop.set()
        if start_worker:
            worker.join(timeout=10)
        engine.dispose()

    app = FastAPI(title="PPRL Broker", version="1.0.0", lifespan=lifespan,
                  docs_url=None, redoc_url=None, openapi_url=None)
    app.state.settings, app.state.sessions = settings, sessions
    # Volatile relay only: the sending hospital retains the durable copy until ack.
    pending_notes = {}
    pending_lock = threading.RLock()

    @app.middleware("http")
    async def headers(request, call_next):
        length = request.headers.get("content-length")
        if request.method == "POST" and length and (not length.isdigit() or int(length) > settings.max_bytes + 65536):
            return JSONResponse({"detail": "Upload exceeds the request limit"}, status_code=413)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; connect-src 'self'; img-src 'self' data:; object-src 'none'; frame-ancestors 'none'; base-uri 'self'"
        return response

    @app.get("/api/health", responses={200: {"model": contract.Health}})
    def health():
        try:
            with engine.connect() as db:
                db.execute(text("SELECT 1 FROM alembic_version LIMIT 1"))
        except Exception:
            raise HTTPException(503, "Database unavailable") from None
        return {"status": "ok"}

    @app.post("/api/v1/submissions", status_code=202, responses={202: {"model": contract.Submission}})
    def submit(file: UploadFile = File(...), idempotency_key: str = Header(...), site: str = Depends(hospital_identity)):
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,120}", idempotency_key):
            raise HTTPException(422, "Invalid idempotency identifier")
        try:
            data = file.file.read(settings.max_bytes + 1)
        finally:
            file.file.close()
        if len(data) > settings.max_bytes:
            raise HTTPException(413, "Upload exceeds the file limit")
        digest = hashlib.sha256(data).hexdigest()
        error, rows, duplicates = None, [], 0
        try:
            rows, duplicates = validate_csv(data, site, settings)
        except ValidationError as exc:
            error = str(exc)
        with sessions.begin() as db:
            # Serialize acceptance so sequence order follows committed acceptance.
            db.execute(text("SELECT pg_advisory_xact_lock(72423020)"))
            previous = db.scalar(select(Submission).where(Submission.site_id == site,
                                                          Submission.idempotency_key == idempotency_key))
            if previous:
                if previous.digest != digest:
                    raise HTTPException(409, "Submission identifier already used with different content")
                if previous.status == "failed":
                    if error:
                        raise HTTPException(422, error)
                    previous.status, previous.error, previous.payload = "queued", None, rows
                response = submission_view(previous)
                rejected = previous.status == "rejected"
            else:
                s = Submission(site_id=site, idempotency_key=idempotency_key, digest=digest,
                               payload=rows, row_count=len(rows), duplicate_count=duplicates,
                               status="rejected" if error else "queued", error=error)
                db.add(s)
                db.flush()
                db.add(AuditEvent(submission_id=s.id, event="submission_rejected" if error else "submission_accepted"))
                response, rejected = submission_view(s), bool(error)
        if rejected:
            from fastapi.encoders import jsonable_encoder
            return JSONResponse({"detail": response["error"], "submission": jsonable_encoder(response)}, status_code=422)
        return response

    @app.post("/api/v1/submissions/records", status_code=202, responses={202: {"model": contract.RecordReceipt}})
    def submit_record(record: TokenRecord, idempotency_key: str = Header(...),
                      x_submission_digest: str = Header(...), x_record_index: int = Header(...),
                      x_token_index: int = Header(...), x_token_count: int = Header(...),
                      x_original_filename: str = Header(...), x_token_version: str = Header(...),
                      x_key_id: str = Header(...), x_method: str = Header(...),
                      site: str = Depends(hospital_identity)):
        response = accept_record(sessions, settings, site, record, idempotency_key,
                                 x_submission_digest, x_record_index, x_token_index,
                                 x_token_count, x_original_filename, x_token_version, x_key_id, x_method)
        if response["status"] == "rejected":
            from fastapi.encoders import jsonable_encoder
            return JSONResponse({"detail": response["error"], "submission": jsonable_encoder(response)}, status_code=422)
        return response

    def owned(db, sid, site):
        s = db.scalar(select(Submission).where(Submission.id == sid, Submission.site_id == site))
        if s is None:
            raise HTTPException(404, "Submission not found")
        return s

    @app.get("/api/v1/submissions/{sid}", responses={200: {"model": contract.Submission}})
    def submission(sid: uuid.UUID, site: str = Depends(hospital_identity)):
        with sessions() as db:
            return submission_view(owned(db, sid, site))

    @app.get("/api/v1/submissions/{sid}/results", responses={200: {"model": contract.SubmissionResults}})
    def results(sid: uuid.UUID, offset: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=100), site: str = Depends(hospital_identity)):
        with sessions() as db:
            s = owned(db, sid, site)
            return {"status": s.status, "items": s.results[offset:offset + limit], "total": len(s.results), "offset": offset, "limit": limit}

    from .information import register_routes
    register_routes(app, sessions, pending_notes, pending_lock)

    admin = [Depends(administrator)]

    class HospitalApproval(BaseModel):
        model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
        id: str = Field(pattern=r"^[0-9]{1,120}$")
        name: str = Field(min_length=1, max_length=200)
        credential_hash: str = Field(pattern=r"^[0-9a-f]{64}$")

    class CertificateApproval(BaseModel):
        model_config = ConfigDict(extra="forbid")
        certificate_pem: str = Field(min_length=1, max_length=16384)

    class ApplicationCertificateApproval(BaseModel):
        model_config = ConfigDict(extra="forbid")
        certificate_pem: str = Field(min_length=1, max_length=16384)
        purpose: str = Field(pattern=r"^(encryption|signing)$")

    def application_certificate_view(cert):
        return {"id": cert.id, "hospital_id": cert.hospital_id, "purpose": cert.purpose,
                "certificate_pem": cert.certificate_pem, "fingerprint": cert.fingerprint,
                "key_id": cert.fingerprint, "serial_number": cert.serial_number, "issuer": cert.issuer,
                "issued_at": cert.issued_at, "expires_at": cert.expires_at, "status": cert.status,
                "is_current": cert.is_current, "registered_at": cert.registered_at, "approved_at": cert.approved_at}

    @app.post("/api/v1/admin/hospitals/{site}/application-certificates", status_code=201, dependencies=admin,
              responses={201: {"model": contract.ApplicationCertificate}})
    def approve_application_certificate(site: str, body: ApplicationCertificateApproval):
        if not re.fullmatch(r"\s*-----BEGIN CERTIFICATE-----[A-Za-z0-9+/=\s]+-----END CERTIFICATE-----\s*", body.certificate_pem):
            raise HTTPException(422, "Expected one PEM certificate")
        try:
            certificate = x509.load_pem_x509_certificate(body.certificate_pem.encode())
            public_key = validate_profile(certificate, site, body.purpose)
        except ValueError:
            raise HTTPException(422, "Certificate profile or identity is invalid") from None
        fingerprint = certificate.fingerprint(hashes.SHA256()).hex()
        issued, expires = certificate.not_valid_before_utc, certificate.not_valid_after_utc
        if not issued <= datetime.now(timezone.utc) < expires:
            raise HTTPException(422, "Certificate is not currently valid")
        with sessions.begin() as db:
            db.execute(text("SELECT pg_advisory_xact_lock(72423035)"))
            hospital = db.scalar(select(Hospital).where(Hospital.id == site).with_for_update())
            if hospital is None or not hospital.enabled:
                raise HTTPException(404, "Active hospital not found")
            if db.scalar(select(ApplicationCertificate).where(ApplicationCertificate.fingerprint == fingerprint)):
                raise HTTPException(409, "Certificate already registered")
            for previous in db.scalars(select(ApplicationCertificate)):
                previous_key = x509.load_pem_x509_certificate(previous.certificate_pem.encode()).public_key()
                if previous_key.public_numbers() == public_key.public_numbers() and (
                        previous.hospital_id != site or previous.purpose != body.purpose):
                    raise HTTPException(409, "Application keys cannot be reused across purposes or hospitals")
            for previous in db.scalars(select(ApplicationCertificate).where(ApplicationCertificate.hospital_id == site,
                    ApplicationCertificate.purpose == body.purpose, ApplicationCertificate.is_current.is_(True))):
                previous.is_current = False
            cert = ApplicationCertificate(hospital_id=site, purpose=body.purpose, certificate_pem=body.certificate_pem,
                fingerprint=fingerprint, serial_number=format(certificate.serial_number, "x"), issuer=certificate.issuer.rfc4514_string(),
                issued_at=issued, expires_at=expires, status="active", is_current=True)
            db.add(cert)
            db.flush()
            db.add(RegistryAuditEvent(hospital_id=site, application_certificate_id=cert.id, event="application_certificate_approved"))
            return application_certificate_view(cert)

    @app.get("/api/v1/admin/hospitals/{site}/application-certificates", dependencies=admin,
             responses={200: {"model": contract.Items[contract.ApplicationCertificate]}})
    def list_application_certificates(site: str):
        with sessions() as db:
            if db.get(Hospital, site) is None:
                raise HTTPException(404, "Hospital not found")
            records = db.scalars(select(ApplicationCertificate).where(ApplicationCertificate.hospital_id == site))
            return {"items": [application_certificate_view(cert) for cert in records]}

    @app.post("/api/v1/admin/application-certificates/{certificate_id}/revoke", dependencies=admin,
              responses={200: {"model": contract.Status}})
    def revoke_application_certificate(certificate_id: uuid.UUID):
        with sessions.begin() as db:
            cert = db.get(ApplicationCertificate, certificate_id)
            if cert is None:
                raise HTTPException(404, "Application certificate not found")
            if cert.status != "revoked":
                cert.status, cert.is_current = "revoked", False
                db.add(RegistryAuditEvent(hospital_id=cert.hospital_id, application_certificate_id=cert.id,
                                          event="application_certificate_revoked"))
            return {"id": cert.id, "status": cert.status}

    @app.get("/api/v1/certificates/{site}/{purpose}", responses={200: {"model": contract.ApplicationCertificate}})
    def certificate_directory(site: str, purpose: str, key_id: str = Query("", max_length=64),
                              requester: str = Depends(hospital_identity)):
        if not settings.certificate_registry:
            raise HTTPException(503, "Certificate directory requires the mTLS certificate registry")
        if purpose not in {"encryption", "signing"} or (key_id and not re.fullmatch(r"[0-9a-f]{64}", key_id)):
            raise HTTPException(422, "Invalid certificate purpose or key identifier")
        with sessions() as db:
            hospital = db.get(Hospital, site)
            if hospital is None or not hospital.enabled:
                raise HTTPException(404, "Active hospital not found")
            now = datetime.now(timezone.utc)
            query = select(ApplicationCertificate).where(ApplicationCertificate.hospital_id == site,
                ApplicationCertificate.purpose == purpose, ApplicationCertificate.status == "active",
                ApplicationCertificate.issued_at <= now, ApplicationCertificate.expires_at > now)
            query = query.where(ApplicationCertificate.fingerprint == key_id) if key_id else query.where(ApplicationCertificate.is_current.is_(True))
            cert = db.scalar(query)
            if cert is None:
                raise HTTPException(404, "Active application certificate not found")
            return application_certificate_view(cert)

    @app.get("/api/v1/admin/hospitals", dependencies=admin, responses={200: {"model": contract.Page[contract.Hospital]}})
    def hospitals(offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=100)):
        with sessions() as db:
            return page(db, select(Hospital).order_by(Hospital.id), offset, limit,
                        lambda hospital: {"id": hospital.id, "name": hospital.name,
                            "status": "active" if hospital.enabled else "disabled",
                            "registered_at": hospital.registered_at, "approved_at": hospital.approved_at})

    @app.post("/api/v1/admin/hospitals", status_code=201, dependencies=admin,
              responses={201: {"model": contract.HospitalCreated}})
    def approve_hospital(body: HospitalApproval):
        with sessions.begin() as db:
            if db.get(Hospital, body.id):
                raise HTTPException(409, "Hospital already exists")
            if db.scalar(select(Hospital).where(Hospital.credential_hash == body.credential_hash)):
                raise HTTPException(409, "Credential is already in use")
            timestamp = datetime.now(timezone.utc)
            db.add(Hospital(id=body.id, name=body.name, credential_hash=body.credential_hash,
                            enabled=True, registered_at=timestamp, approved_at=timestamp))
            db.flush()
            db.add(RegistryAuditEvent(hospital_id=body.id, event="hospital_approved"))
        return {"id": body.id, "name": body.name, "status": "active"}

    @app.post("/api/v1/admin/hospitals/{site}/certificates", status_code=201, dependencies=admin,
              responses={201: {"model": contract.CertificateCreated}})
    def approve_certificate(site: str, body: CertificateApproval):
        try:
            certificate = x509.load_pem_x509_certificate(body.certificate_pem.encode())
            try:
                usage = certificate.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
                if ENCRYPTION_EKU in usage or SIGNING_EKU in usage:
                    raise ValueError("Application certificate cannot be registered for mTLS")
            except x509.ExtensionNotFound:
                pass  # Preserve existing TLS registration; Nginx enforces TLS purpose.
        except ValueError:
            raise HTTPException(422, "Invalid TLS client certificate or purpose") from None
        fingerprint = certificate.fingerprint(hashes.SHA256()).hex()
        issued = certificate.not_valid_before_utc
        expires = certificate.not_valid_after_utc
        if not issued <= datetime.now(timezone.utc) < expires:
            raise HTTPException(422, "Certificate is not currently valid")
        with sessions.begin() as db:
            hospital = db.get(Hospital, site)
            if hospital is None or not hospital.enabled:
                raise HTTPException(404, "Active hospital not found")
            if db.scalar(select(HospitalCertificate).where(HospitalCertificate.fingerprint == fingerprint)):
                raise HTTPException(409, "Certificate already registered")
            cert = HospitalCertificate(hospital_id=site, fingerprint=fingerprint,
                serial_number=format(certificate.serial_number, "x"), issued_at=issued,
                expires_at=expires, status="active")
            db.add(cert)
            db.flush()
            db.add(RegistryAuditEvent(hospital_id=site, certificate_id=cert.id, event="certificate_approved"))
            return {"id": cert.id, "hospital_id": site, "fingerprint": fingerprint,
                    "serial_number": cert.serial_number, "expires_at": expires, "status": cert.status}

    @app.post("/api/v1/admin/certificates/{certificate_id}/revoke", dependencies=admin,
              responses={200: {"model": contract.Status}})
    def revoke_certificate(certificate_id: uuid.UUID):
        with sessions.begin() as db:
            cert = db.get(HospitalCertificate, certificate_id)
            if cert is None:
                raise HTTPException(404, "Certificate not found")
            if cert.status != "revoked":
                cert.status = "revoked"
                db.add(RegistryAuditEvent(hospital_id=cert.hospital_id, certificate_id=cert.id,
                                          event="certificate_revoked"))
            return {"id": cert.id, "status": cert.status}

    @app.get("/api/v1/admin/hospitals/{site}/certificates", dependencies=admin,
             responses={200: {"model": contract.Items[contract.Certificate]}})
    def list_certificates(site: str):
        with sessions() as db:
            if db.get(Hospital, site) is None:
                raise HTTPException(404, "Hospital not found")
            records = db.scalars(select(HospitalCertificate).where(HospitalCertificate.hospital_id == site))
            return {"items": [{"id": c.id, "hospital_id": c.hospital_id,
                "fingerprint": c.fingerprint, "serial_number": c.serial_number,
                "issued_at": c.issued_at, "expires_at": c.expires_at,
                "status": c.status} for c in records]}

    @app.post("/api/v1/admin/hospitals/{site}/disable", dependencies=admin,
              responses={200: {"model": contract.HospitalStatus}})
    def disable_hospital(site: str):
        with sessions.begin() as db:
            hospital = db.get(Hospital, site)
            if hospital is None:
                raise HTTPException(404, "Hospital not found")
            if hospital.enabled:
                hospital.enabled = False
                db.add(RegistryAuditEvent(hospital_id=site, event="hospital_disabled"))
            return {"id": hospital.id, "status": "disabled"}

    @app.post("/api/v1/admin/hospitals/{site}/enable", dependencies=admin,
              responses={200: {"model": contract.HospitalStatus}})
    def enable_hospital(site: str):
        with sessions.begin() as db:
            hospital = db.get(Hospital, site)
            if hospital is None:
                raise HTTPException(404, "Hospital not found")
            if not hospital.enabled:
                hospital.enabled = True
                hospital.approved_at = datetime.now(timezone.utc)
                db.add(RegistryAuditEvent(hospital_id=site, event="hospital_enabled"))
            return {"id": hospital.id, "status": "active"}

    @app.get("/api/v1/admin/registry-audit", dependencies=admin,
             responses={200: {"model": contract.Page[contract.RegistryEvent]}})
    def registry_audit(site: str = Query("", max_length=120), offset: int = Query(0, ge=0),
                       limit: int = Query(50, ge=1, le=100)):
        query = select(RegistryAuditEvent)
        if site:
            query = query.where(RegistryAuditEvent.hospital_id == site)
        with sessions() as db:
            return page(db, query.order_by(RegistryAuditEvent.created_at.desc(), RegistryAuditEvent.id),
                        offset, limit, lambda event: {"id": event.id, "hospital_id": event.hospital_id,
                            "certificate_id": event.certificate_id, "application_certificate_id": event.application_certificate_id, "event": event.event,
                            "actor": event.actor, "created_at": event.created_at})

    @app.get("/api/v1/admin/overview", dependencies=admin, responses={200: {"model": contract.Overview}})
    def overview():
        with sessions() as db:
            counts = {name: db.scalar(select(func.count()).select_from(model)) for name, model in
                      (("patients", GlobalPatient), ("hospital_records", HospitalRecord), ("submissions", Submission), ("linked_records", Membership))}
            counts["pending_reviews"] = db.scalar(select(func.count()).select_from(ReviewCase).where(ReviewCase.status == "open"))
            counts["queued_submissions"] = db.scalar(select(func.count()).select_from(Submission).where(Submission.status == "queued"))
            return counts

    def patient_summary(db, p):
        return {"id": p.id, "first_received_at": p.first_received_at, "latest_received_at": p.latest_received_at,
                "hospital_count": db.scalar(select(func.count()).select_from(Membership).where(Membership.patient_id == p.id))}

    @app.get("/api/v1/admin/patients", dependencies=admin, responses={200: {"model": contract.Page[contract.Patient]}})
    def patients(q: str = Query("", max_length=200), offset: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=100)):
        query = select(GlobalPatient)
        if q:
            local_matches = (select(Membership.patient_id).join(HospitalRecord, Membership.record_id == HospitalRecord.id)
                             .where(HospitalRecord.local_patient_id.contains(q, autoescape=True)))
            query = query.where(cast(GlobalPatient.id, String).contains(q, autoescape=True) | GlobalPatient.id.in_(local_matches))
        with sessions() as db:
            return page(db, query.order_by(GlobalPatient.latest_received_at.desc(), GlobalPatient.id), offset, limit, lambda p: patient_summary(db, p))

    @app.get("/api/v1/admin/patients/{pid}", dependencies=admin, responses={200: {"model": contract.PatientDetail}})
    def patient_detail(pid: uuid.UUID):
        with sessions() as db:
            p = db.get(GlobalPatient, pid)
            if p is None:
                raise HTTPException(404, "Patient not found")
            records = db.scalars(select(HospitalRecord).join(Membership, HospitalRecord.id == Membership.record_id).where(Membership.patient_id == pid))
            result = patient_summary(db, p)
            result["members"] = [record_view(r) for r in records]
            return result

    @app.get("/api/v1/admin/records/{rid}/versions", dependencies=admin,
             responses={200: {"model": contract.Page[contract.RecordVersion]}})
    def history(rid: uuid.UUID, offset: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=100)):
        with sessions() as db:
            r = db.get(HospitalRecord, rid)
            if r is None:
                raise HTTPException(404, "Record not found")
            def view(v):
                return {"id": v.id, "received_at": v.received_at, "submission_id": v.submission_id,
                        "token_version": v.token_version, "key_id": v.key_id, "token_count": sum(bool(t) for t in v.tokens),
                        "active_for_matching": v.id == r.matching_version_id,
                        "assessments": [assessment_view(a) for a in db.scalars(select(Assessment).where(Assessment.version_id == v.id))]}
            return page(db, select(RecordVersion).where(RecordVersion.record_id == rid).order_by(RecordVersion.received_at.desc(), RecordVersion.id), offset, limit, view)

    @app.get("/api/v1/admin/submissions", dependencies=admin, responses={200: {"model": contract.Page[contract.Submission]}})
    def admin_submissions(offset: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=100), status: str = Query("", max_length=30)):
        query = select(Submission)
        if status:
            query = query.where(Submission.status == status)
        with sessions() as db:
            return page(db, query.order_by(Submission.sequence.desc()), offset, limit, submission_view)

    @app.get("/api/v1/admin/submissions/{sid}", dependencies=admin, responses={200: {"model": contract.SubmissionDetail}})
    def admin_submission(sid: uuid.UUID, offset: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=100)):
        with sessions() as db:
            s = db.scalar(select(Submission).where(Submission.id == sid))
            if s is None:
                raise HTTPException(404, "Submission not found")
            return {**submission_view(s), "items": s.results[offset:offset + limit], "total": len(s.results), "offset": offset, "limit": limit}

    @app.get("/api/v1/admin/reviews", dependencies=admin, responses={200: {"model": contract.Page[contract.Review]}})
    def reviews(offset: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=100)):
        with sessions() as db:
            def view(r):
                return {"id": r.id, "reason": r.reason, "created_at": r.created_at,
                        "record": record_view(db.get(HospitalRecord, r.record_id))}
            return page(db, select(ReviewCase).where(ReviewCase.status == "open").order_by(ReviewCase.created_at.desc(), ReviewCase.id), offset, limit, view)

    @app.get("/api/v1/admin/reviews/{rid}", dependencies=admin, responses={200: {"model": contract.ReviewDetail}})
    def review_detail(rid: uuid.UUID):
        with sessions() as db:
            r = db.get(ReviewCase, rid)
            if r is None:
                raise HTTPException(404, "Review not found")
            return {"id": r.id, "reason": r.reason, "status": r.status, "record": record_view(db.get(HospitalRecord, r.record_id)),
                    "assessments": [assessment_view(a) for a in db.scalars(select(Assessment).where(Assessment.version_id == r.version_id))]}

    static = Path(settings.static_dir)
    if (static / "assets").is_dir():
        app.mount("/assets", StaticFiles(directory=static / "assets"), name="assets")

    @app.get("/", include_in_schema=False)
    def dashboard():
        if not (static / "index.html").is_file():
            raise HTTPException(404, "Build the broker dashboard first")
        return FileResponse(static / "index.html")

    return app
