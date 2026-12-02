"""Hospital-only patient storage; never imported by the broker."""
from __future__ import annotations

import csv
import hashlib
import json
import os
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import (Column, DateTime, ForeignKey, Integer, JSON, String,
                        Text, UniqueConstraint, create_engine, event, select, text)
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import declarative_base, sessionmaker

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

    def get_patient(self, hospital_id, local_patient_id):
        """Internal lookup for a future authorized exchange; not an HTTP endpoint."""
        site = str(hospital_id)
        if self.hospital_id and site != self.hospital_id:
            raise ValueError("This database belongs to a different hospital")
        with self.transaction() as db:
            patient = db.scalar(select(Patient).where(Patient.hospital_id == site,
                                                     Patient.local_patient_id == str(local_patient_id)))
            if patient is None:
                return None
            version = db.get(PatientVersion, patient.current_version_id) if patient.current_version_id else None
            return {"hospital_id": site, "local_patient_id": patient.local_patient_id,
                    "details": version.confirmed_details if version else None,
                    "visits": [v.data for v in db.scalars(select(Visit).where(Visit.patient_id == patient.id).order_by(Visit.id))]}


def configured_store():
    url = os.environ.get("HOSPITAL_DATABASE_URL", "").strip()
    return HospitalStore(url, hospital_id=os.environ.get("HOSPITAL_ID")) if url else None
