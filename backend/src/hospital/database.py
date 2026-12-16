"""Hospital-only patient storage; never imported by the broker."""
from __future__ import annotations

import csv
import hashlib
import json
import os
import re
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import (Column, DateTime, ForeignKey, Integer, JSON, String,
                        Text, UniqueConstraint, create_engine, event, func, select, text)
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import declarative_base, defer, sessionmaker

from .cleaning import LINKAGE_COLUMNS

Base = declarative_base()


def now():
    return datetime.now(timezone.utc)


def identifier():
    return uuid.uuid4().hex


class HospitalStorageError(RuntimeError):
    pass


class Upload(Base):
    __tablename__ = "uploads"
    id = Column(String(32), primary_key=True, default=identifier)
    job_id = Column(String(32), nullable=False)
    file_id = Column(String(10), nullable=False)
    hospital_id = Column(String(120), index=True)
    filename = Column(String(120), nullable=False)
    source_sha256 = Column(String(64), nullable=False)
    source_path = Column(Text, nullable=False)
    received_at = Column(DateTime(timezone=True), nullable=False, default=now)
    completed_at = Column(DateTime(timezone=True))
    status = Column(String(30), nullable=False, default="uploaded")
    input_rows = Column(Integer)
    accepted_rows = Column(Integer)
    patient_count = Column(Integer)
    __table_args__ = (UniqueConstraint("job_id", "file_id"),)


class Patient(Base):
    __tablename__ = "patients"
    id = Column(String(32), primary_key=True, default=identifier)
    hospital_id = Column(String(120), nullable=False)
    local_patient_id = Column(String(200), nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, default=now)
    current_version_id = Column(String(32), ForeignKey(
        "patient_versions.id", use_alter=True, name="fk_hospital_current_version"))
    __table_args__ = (UniqueConstraint("hospital_id", "local_patient_id"),)


class Visit(Base):
    __tablename__ = "patient_visits"
    id = Column(String(32), primary_key=True, default=identifier)
    patient_id = Column(ForeignKey("patients.id"), nullable=False, index=True)
    fingerprint = Column(String(64), nullable=False)
    visit_date = Column(Text, nullable=False, default="")
    admission_date = Column(Text, nullable=False, default="")
    discharge_date = Column(Text, nullable=False, default="")
    diagnosis = Column(Text, nullable=False, default="")
    treatment = Column(Text, nullable=False, default="")
    note = Column(Text, nullable=False, default="")
    # Preserve every cleaned CSV column, including additional clinical fields.
    data = Column(JSON, nullable=False)
    __table_args__ = (UniqueConstraint("patient_id", "fingerprint"),)


class UploadVisit(Base):
    __tablename__ = "upload_visits"
    upload_id = Column(ForeignKey("uploads.id"), primary_key=True)
    visit_id = Column(ForeignKey("patient_visits.id"), primary_key=True)
    row_number = Column(Integer, nullable=False)


class PatientVersion(Base):
    __tablename__ = "patient_versions"
    id = Column(String(32), primary_key=True, default=identifier)
    patient_id = Column(ForeignKey("patients.id"), nullable=False, index=True)
    upload_id = Column(ForeignKey("uploads.id"), nullable=False, index=True)
    status = Column(String(30), nullable=False, default="prepared")
    proposed_details = Column(JSON, nullable=False)
    confirmed_details = Column(JSON)
    review_fields = Column(JSON, nullable=False, default=list)
    review_choices = Column(JSON, nullable=False, default=dict)
    confirmed_at = Column(DateTime(timezone=True))
    __table_args__ = (UniqueConstraint("patient_id", "upload_id"),)


class InformationResponse(Base):
    __tablename__ = "information_responses"
    id = Column(String(32), primary_key=True, default=identifier)
    hospital_id = Column(String(120), nullable=False, index=True)
    direction = Column(String(12), nullable=False)
    request_id = Column(String(36), nullable=False)
    peer_site = Column(String(120), nullable=False)
    local_patient_id = Column(String(200), nullable=False)
    recorded_at = Column(DateTime(timezone=True), nullable=False, default=now)
    status = Column(String(30), nullable=False)
    selection_digest = Column(String(64))
    payload = Column(JSON, nullable=False)
    __table_args__ = (UniqueConstraint("hospital_id", "direction", "request_id", "peer_site"),)


class ReceivedMessage(Base):
    """Persistent replay record; stored in the same transaction as the response."""
    __tablename__ = "received_messages"
    message_id = Column(String(32), primary_key=True)
    envelope_digest = Column(String(64), nullable=False)
    hospital_id = Column(String(120), nullable=False)
    sender_site = Column(String(120), nullable=False)
    request_id = Column(String(36), nullable=False)
    response_id = Column(ForeignKey("information_responses.id"), nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, default=now)


class SignedResponseEvidence(Base):
    """Encrypted signed envelope and public certificate retained for local audit."""
    __tablename__ = "signed_response_evidence"
    message_id = Column(ForeignKey("received_messages.message_id"), primary_key=True)
    envelope = Column(JSON, nullable=False)
    signing_certificate_pem = Column(Text, nullable=False)


class OutgoingRequestBinding(Base):
    __tablename__ = "outgoing_request_bindings"
    request_id = Column(String(36), primary_key=True)
    hospital_id = Column(String(120), nullable=False)
    local_patient_id = Column(String(200), nullable=False)
    recipients = Column(JSON, nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, default=now)


class CertificateCheckpoint(Base):
    __tablename__ = "certificate_checkpoints"
    hospital_id = Column(String(120), primary_key=True)
    purpose = Column(String(20), primary_key=True)
    fingerprint = Column(String(64), nullable=False)
    issued_at = Column(DateTime(timezone=True), nullable=False)


class CRLCheckpoint(Base):
    __tablename__ = "crl_checkpoints"
    issuer_fingerprint = Column(String(64), primary_key=True)
    number = Column(Integer, nullable=False)
    last_update = Column(DateTime(timezone=True), nullable=False)
    digest = Column(String(64), nullable=False)


def read_rows(path):
    with Path(path).open(encoding="utf-8-sig", newline="") as source:
        reader = csv.DictReader(source)
        if not reader.fieldnames or len(set(reader.fieldnames)) != len(reader.fieldnames):
            raise ValueError("Invalid local storage input")
        rows = list(reader)
    if any(None in row or any(value is None for value in row.values()) for row in rows):
        raise ValueError("Invalid local storage row")
    return rows


def utc(value):
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


class HospitalStore:
    def __init__(self, url, *, hospital_id=None):
        if not url.startswith(("postgresql+psycopg://", "sqlite")):
            raise HospitalStorageError("Unsupported hospital database configuration")
        self.hospital_id = hospital_id.removeprefix("hospital") if hospital_id else None
        options = {"connect_args": {"check_same_thread": False}} if url.startswith("sqlite") else {}
        try:
            self.engine = create_engine(url, pool_pre_ping=True, hide_parameters=True, **options)
            if self.engine.dialect.name == "sqlite":
                @event.listens_for(self.engine, "connect")
                def sqlite_foreign_keys(connection, _):
                    connection.execute("PRAGMA foreign_keys=ON")
            self.sessions = sessionmaker(self.engine, expire_on_commit=False)
            self.lock = threading.RLock()
            Base.metadata.create_all(self.engine)
        except SQLAlchemyError:
            raise HospitalStorageError("Hospital database is unavailable") from None

    @contextmanager
    def transaction(self):
        try:
            with self.lock, self.sessions.begin() as db:
                if self.engine.dialect.name == "postgresql":
                    db.execute(text("SELECT pg_advisory_xact_lock(72423031)"))
                yield db
        except SQLAlchemyError:
            raise HospitalStorageError("Hospital data could not be saved. Retry this file.") from None

    def check(self):
        try:
            with self.engine.connect() as db:
                db.execute(select(Upload.id).limit(1))
        except SQLAlchemyError:
            raise HospitalStorageError("Hospital database is unavailable") from None

    def close(self):
        self.engine.dispose()

    def register_upload(self, job_id, file_id, source):
        source = Path(source).resolve()
        digest = hashlib.sha256(source.read_bytes()).hexdigest()
        with self.transaction() as db:
            upload = db.scalar(select(Upload).where(Upload.job_id == job_id, Upload.file_id == file_id))
            if upload is None:
                upload = Upload(job_id=job_id, file_id=file_id, filename=source.name,
                                source_sha256=digest, source_path=str(source))
                db.add(upload)
                db.flush()
            elif upload.source_sha256 != digest:
                raise ValueError("The original upload changed. Upload the file as a new job.")
            return upload.id

    def mark(self, upload_id, status):
        with self.transaction() as db:
            upload = db.get(Upload, upload_id)
            if upload is None:
                raise ValueError("Hospital upload not found")
            if upload.status != "stored":
                upload.status = status

    def save_prepared(self, upload_id, summary):
        visits = read_rows(summary["cleaned_file"])
        proposals = read_rows(summary["linkage_patient_file"])
        site = str(summary["hospital_id"])
        if self.hospital_id and site != self.hospital_id:
            raise ValueError("This file belongs to a different hospital")
        conflicts = json.loads(Path(summary["conflicts_file"]).read_text(encoding="utf-8"))["patients"]
        review = {p["local_patient_id"]: p["fields"] for p in conflicts}
        if len(visits) != summary["cleaned_visit_rows"] or len(proposals) != summary["patient_linkage_rows"]:
            raise ValueError("Local storage row counts do not agree")
        with self.transaction() as db:
            upload = db.get(Upload, upload_id)
            if upload is None or hashlib.sha256(Path(upload.source_path).read_bytes()).hexdigest() != upload.source_sha256:
                raise ValueError("The original upload changed. Upload the file as a new job.")
            if upload.hospital_id and upload.hospital_id != site:
                raise ValueError("Hospital identity changed within an upload")
            patients = {}
            for row in proposals:
                pid = row.get("local_patient_id", "")
                if row.get("hospital_id") != site or not pid or pid in patients:
                    raise ValueError("Invalid local patient identity")
                patient = db.scalar(select(Patient).where(Patient.hospital_id == site, Patient.local_patient_id == pid))
                if patient is None:
                    patient = Patient(hospital_id=site, local_patient_id=pid)
                    db.add(patient)
                    db.flush()
                patients[pid] = patient
                version = db.scalar(select(PatientVersion).where(
                    PatientVersion.patient_id == patient.id, PatientVersion.upload_id == upload_id))
                if version is None:
                    db.add(PatientVersion(patient_id=patient.id, upload_id=upload_id,
                        status="awaiting_review" if pid in review else "prepared",
                        proposed_details={key: row[key] for key in LINKAGE_COLUMNS},
                        review_fields=review.get(pid, [])))
            for number, row in enumerate(visits, 1):
                if row.get("hospital_id") != site or row.get("local_patient_id") not in patients:
                    raise ValueError("Visit identity does not agree with the patient rows")
                patient = patients[row["local_patient_id"]]
                fingerprint = hashlib.sha256(json.dumps(row, sort_keys=True, separators=(",", ":"),
                                                        ensure_ascii=False).encode()).hexdigest()
                visit = db.scalar(select(Visit).where(Visit.patient_id == patient.id, Visit.fingerprint == fingerprint))
                if visit is None:
                    visit = Visit(patient_id=patient.id, fingerprint=fingerprint, data=row,
                        visit_date=row.get("visit_date", ""), admission_date=row.get("admission_date", ""),
                        discharge_date=row.get("discharge_date", ""),
                        diagnosis=row.get("diagnosis_code", row.get("diagnosis", "")),
                        treatment=row.get("treatment", ""), note=row.get("note", ""))
                    db.add(visit)
                    db.flush()
                if db.get(UploadVisit, (upload_id, visit.id)) is None:
                    db.add(UploadVisit(upload_id=upload_id, visit_id=visit.id, row_number=number))
                    db.flush()
            upload.hospital_id = site
            upload.input_rows = summary["input_rows"]
            upload.accepted_rows = len(visits)
            upload.patient_count = len(patients)
            if upload.status != "stored":
                upload.status = "awaiting_review" if conflicts else "prepared"
            return {"status": upload.status, "patients": len(patients), "visit_rows": len(visits)}

    def confirm(self, upload_id, summary, resolutions=None):
        rows = read_rows(summary["linkage_patient_file"])
        with self.transaction() as db:
            upload = db.get(Upload, upload_id)
            if upload is None or upload.patient_count != len(rows):
                raise ValueError("Hospital upload is not prepared")
            for row in rows:
                if row.get("hospital_id") != upload.hospital_id:
                    raise ValueError("Confirmed hospital identity changed")
                patient = db.scalar(select(Patient).where(Patient.hospital_id == upload.hospital_id,
                                                          Patient.local_patient_id == row["local_patient_id"]))
                version = db.scalar(select(PatientVersion).where(PatientVersion.patient_id == patient.id,
                                                                 PatientVersion.upload_id == upload_id)) if patient else None
                if version is None:
                    raise ValueError("Confirmed patient was not prepared")
                details = {key: row[key] for key in LINKAGE_COLUMNS}
                choices = (resolutions or {}).get(row["local_patient_id"], {})
                if version.status == "confirmed" and (version.confirmed_details != details or version.review_choices != choices):
                    raise ValueError("Different decisions have already been saved for this upload")
                version.status = "confirmed"
                version.confirmed_details = details
                version.review_choices = choices
                version.confirmed_at = version.confirmed_at or now()
                current = db.get(PatientVersion, patient.current_version_id) if patient.current_version_id else None
                current_upload = db.get(Upload, current.upload_id) if current else None
                if current_upload is None or utc(upload.received_at) >= utc(current_upload.received_at):
                    patient.current_version_id = version.id
            upload.status = "stored"
            upload.completed_at = upload.completed_at or now()
            return {"status": "stored", "patients": upload.patient_count, "visit_rows": upload.accepted_rows}

    def save_information_response(self, site, direction, request_id, peer, patient_id, payload, status, selection_digest=None, recorded_at=None):
        if self.hospital_id and str(site) != self.hospital_id:
            raise ValueError("This database belongs to a different hospital")
        with self.transaction() as db:
            record = db.scalar(select(InformationResponse).where(InformationResponse.hospital_id == str(site),
                InformationResponse.direction == direction, InformationResponse.request_id == str(request_id),
                InformationResponse.peer_site == str(peer)))
            if record is None:
                record = InformationResponse(hospital_id=str(site), direction=direction, request_id=str(request_id),
                    peer_site=str(peer), local_patient_id=str(patient_id), payload=payload, status=status,
                    selection_digest=selection_digest, recorded_at=recorded_at or now())
                db.add(record)
            elif record.payload != payload or record.local_patient_id != str(patient_id):
                raise ValueError("A different information response is already saved")
            elif record.status != "received":
                record.status = status
            db.flush()
            return record.id

    def save_outgoing_request_binding(self, site, request_id, patient_id, recipients):
        site, request_id = str(site), str(request_id)
        if self.hospital_id and site != self.hospital_id:
            raise ValueError("This database belongs to a different hospital")
        if str(uuid.UUID(request_id)) != request_id or not isinstance(recipients, list) or any(
                not isinstance(peer, str) or not re.fullmatch(r"[0-9]+", peer) or peer == site for peer in recipients):
            raise ValueError("Invalid request binding")
        recipients = sorted(set(recipients))
        with self.transaction() as db:
            record = db.get(OutgoingRequestBinding, request_id)
            if record is None:
                db.add(OutgoingRequestBinding(request_id=request_id, hospital_id=site,
                                             local_patient_id=str(patient_id), recipients=recipients))
            elif (record.hospital_id, record.local_patient_id, record.recipients) != (site, str(patient_id), recipients):
                raise ValueError("Conflicting request binding")

    def outgoing_request_binding(self, site, request_id, sender):
        with self.transaction() as db:
            record = db.get(OutgoingRequestBinding, str(request_id))
            if record is None or record.hospital_id != str(site) or str(sender) not in record.recipients:
                raise ValueError("Response is not associated with an expected local request")
            return record.local_patient_id

    def checkpoint_certificate(self, site, purpose, fingerprint, issued_at):
        if not re.fullmatch(r"[0-9]+", str(site)) or purpose != "encryption" or not re.fullmatch(r"[0-9a-f]{64}", fingerprint):
            raise ValueError("Invalid certificate checkpoint")
        with self.transaction() as db:
            entry = db.get(CertificateCheckpoint, (str(site), purpose))
            if entry is None:
                db.add(CertificateCheckpoint(hospital_id=str(site), purpose=purpose, fingerprint=fingerprint, issued_at=issued_at))
            elif utc(entry.issued_at) > utc(issued_at) or (utc(entry.issued_at) == utc(issued_at) and entry.fingerprint != fingerprint):
                raise ValueError("Certificate rollback or ambiguous rotation")
            elif utc(entry.issued_at) < utc(issued_at):
                entry.issued_at, entry.fingerprint = issued_at, fingerprint

    def checkpoint_crl(self, issuer_fingerprint, number, last_update, digest):
        if (not re.fullmatch(r"[0-9a-f]{64}", issuer_fingerprint) or not re.fullmatch(r"[0-9a-f]{64}", digest)
                or not 0 <= number <= 2147483647):
            raise ValueError("Invalid CRL checkpoint")
        with self.transaction() as db:
            entry = db.get(CRLCheckpoint, issuer_fingerprint)
            if entry is None:
                db.add(CRLCheckpoint(issuer_fingerprint=issuer_fingerprint, number=number, last_update=last_update, digest=digest))
            elif number < entry.number or utc(last_update) < utc(entry.last_update) or (
                    number == entry.number and (utc(last_update) != utc(entry.last_update) or digest != entry.digest)):
                raise ValueError("CRL rollback or inconsistent CRL number")
            elif number > entry.number:
                entry.number, entry.last_update, entry.digest = number, last_update, digest

    def save_verified_response(self, *, site, sender, request_id, patient_id, message_id, envelope_digest, payload,
                               envelope=None, signing_certificate_pem=None):
        """Atomically persist a verified response, replay marker and supplied evidence.

        Caller must first authenticate the envelope, bind it to a locally
        expected request, and decrypt it. This method does not verify signatures.
        The evidence consists only of the encrypted envelope and public signing
        certificate; plaintext remains in the local response payload.
        """
        site, sender, request_id = str(site), str(sender), str(request_id)
        if (envelope is None) != (signing_certificate_pem is None):
            raise ValueError("Signed evidence must include both envelope and certificate")
        if self.hospital_id and site != self.hospital_id:
            raise ValueError("This database belongs to a different hospital")
        if (not re.fullmatch(r"[0-9a-f]{32}", message_id) or not re.fullmatch(r"[0-9a-f]{64}", envelope_digest)
                or not re.fullmatch(r"[0-9]+", sender) or str(uuid.UUID(request_id)) != request_id):
            raise ValueError("Invalid verified message metadata")
        with self.transaction() as db:
            binding = db.get(OutgoingRequestBinding, request_id)
            if (binding is None or binding.hospital_id != site or sender not in binding.recipients
                    or binding.local_patient_id != str(patient_id)):
                raise ValueError("Response is not associated with an expected local request")
            seen = db.get(ReceivedMessage, message_id)
            if seen is not None:
                if (seen.envelope_digest, seen.hospital_id, seen.sender_site, seen.request_id) != (
                        envelope_digest, site, sender, request_id):
                    raise ValueError("Conflicting message identifier")
                response = db.get(InformationResponse, seen.response_id)
                if response is None or response.local_patient_id != str(patient_id) or response.payload != payload:
                    raise ValueError("Conflicting saved response")
                evidence = db.get(SignedResponseEvidence, message_id)
                if evidence is not None and envelope is not None and (
                        evidence.envelope != envelope or evidence.signing_certificate_pem != signing_certificate_pem):
                    raise ValueError("Conflicting signed response evidence")
                if evidence is None and envelope is not None:
                    db.add(SignedResponseEvidence(message_id=message_id, envelope=envelope,
                                                  signing_certificate_pem=signing_certificate_pem))
                return {"response_id": response.id, "duplicate": True}
            previous = db.scalar(select(InformationResponse).where(InformationResponse.hospital_id == site,
                InformationResponse.direction == "received", InformationResponse.request_id == request_id,
                InformationResponse.peer_site == sender))
            if previous is not None:
                raise ValueError("A different response already exists for this request and sender")
            response = InformationResponse(hospital_id=site, direction="received", request_id=request_id,
                peer_site=sender, local_patient_id=str(patient_id), payload=payload, status="received")
            db.add(response)
            db.flush()
            db.add(ReceivedMessage(message_id=message_id, envelope_digest=envelope_digest,
                hospital_id=site, sender_site=sender, request_id=request_id, response_id=response.id))
            db.flush()
            if envelope is not None:
                db.add(SignedResponseEvidence(message_id=message_id, envelope=envelope,
                                              signing_certificate_pem=signing_certificate_pem))
            return {"response_id": response.id, "duplicate": False}

    def information_response_status(self, site, request_id, status):
        if self.hospital_id and str(site) != self.hospital_id:
            raise ValueError("This database belongs to a different hospital")
        with self.transaction() as db:
            for record in db.scalars(select(InformationResponse).where(InformationResponse.hospital_id == str(site),
                    InformationResponse.direction == "sent", InformationResponse.request_id == str(request_id))):
                if record.status != "received":
                    record.status = status

    def information_history(self, site, direction, *, offset=0, limit=10, record_id=None, request_id=None):
        if self.hospital_id and str(site) != self.hospital_id:
            raise ValueError("This database belongs to a different hospital")
        query = select(InformationResponse).where(InformationResponse.hospital_id == str(site),
                                                 InformationResponse.direction == direction)
        if record_id:
            query = query.where(InformationResponse.id == record_id)
        if request_id:
            query = query.where(InformationResponse.request_id == str(request_id))
        if not record_id and not request_id:
            query = query.options(defer(InformationResponse.payload))
        with self.transaction() as db:
            total = db.scalar(select(func.count()).select_from(query.subquery()))
            records = list(db.scalars(query.order_by(InformationResponse.recorded_at.desc(), InformationResponse.id)
                                      .offset(offset).limit(limit)))
            verified = set(db.scalars(select(ReceivedMessage.response_id).where(
                ReceivedMessage.response_id.in_([row.id for row in records])))) if direction == "received" else set()
            return {"total": total, "offset": offset, "limit": limit, "items": [
                {"id": row.id, "request_id": row.request_id, "peer_site": row.peer_site,
                 "local_patient_id": row.local_patient_id, "recorded_at": row.recorded_at,
                 "status": row.status, "direction": row.direction,
                 **({"sender_authentication": "signed_verified" if row.id in verified else "unverified_or_legacy"}
                    if direction == "received" else {}),
                 **({"payload": row.payload, "selection_digest": row.selection_digest} if record_id or request_id else {})}
                for row in records]}

    def get_patient(self, hospital_id, local_patient_id, *, offset=0, limit=None, include_visit_ids=False):
        """Read one hospital's confirmed details and cleaned visit observations."""
        site = str(hospital_id)
        if self.hospital_id and site != self.hospital_id:
            raise ValueError("This database belongs to a different hospital")
        with self.transaction() as db:
            patient = db.scalar(select(Patient).where(Patient.hospital_id == site,
                                                     Patient.local_patient_id == str(local_patient_id)))
            if patient is None:
                return None
            version = db.get(PatientVersion, patient.current_version_id) if patient.current_version_id else None
            total = db.scalar(select(func.count()).select_from(Visit).where(Visit.patient_id == patient.id))
            visits = select(Visit).where(Visit.patient_id == patient.id).order_by(Visit.id).offset(offset)
            if limit is not None:
                visits = visits.limit(limit)
            observations = list(db.scalars(visits))
            revision = hashlib.sha256(f"{patient.id}|{patient.current_version_id}|{total}".encode()).hexdigest()
            return {"hospital_id": site, "local_patient_id": patient.local_patient_id,
                    "revision": revision,
                    **({"visit_ids": [v.id for v in observations]} if include_visit_ids else {}),
                    "details": version.confirmed_details if version else None,
                    "details_status": "confirmed" if version else "awaiting_review",
                    "visit_total": total, "offset": offset,
                    "visits": [v.data for v in observations]}


def configured_store():
    url = os.environ.get("HOSPITAL_DATABASE_URL", "").strip()
    return HospitalStore(url, hospital_id=os.environ.get("HOSPITAL_ID")) if url else None
