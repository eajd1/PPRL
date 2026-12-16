"""OpenAPI response contracts for broker views; these do not filter responses."""

from datetime import datetime
from typing import Any, Generic, TypeVar
from uuid import UUID

from pydantic import BaseModel

from ..envelope_schema import SignedEnvelope


T = TypeVar("T")


class Page(BaseModel, Generic[T]):
    items: list[T]
    total: int
    offset: int
    limit: int


class Items(BaseModel, Generic[T]):
    items: list[T]


class Status(BaseModel):
    id: UUID
    status: str


class HospitalStatus(BaseModel):
    id: str
    status: str


class Hospital(HospitalStatus):
    name: str | None
    registered_at: datetime | None
    approved_at: datetime | None


class HospitalCreated(HospitalStatus):
    name: str


class Certificate(BaseModel):
    id: UUID
    hospital_id: str
    fingerprint: str
    serial_number: str
    issued_at: datetime
    expires_at: datetime
    status: str


class CertificateCreated(BaseModel):
    id: UUID
    hospital_id: str
    fingerprint: str
    serial_number: str
    expires_at: datetime
    status: str


class ApplicationCertificate(Certificate):
    purpose: str
    certificate_pem: str
    key_id: str
    issuer: str
    is_current: bool
    registered_at: datetime
    approved_at: datetime


class RegistryEvent(BaseModel):
    id: UUID
    hospital_id: str
    certificate_id: UUID | None
    application_certificate_id: UUID | None
    event: str
    actor: str
    created_at: datetime


class Overview(BaseModel):
    patients: int
    hospital_records: int
    submissions: int
    linked_records: int
    pending_reviews: int
    queued_submissions: int


class Submission(BaseModel):
    id: UUID
    site_id: str
    received_at: datetime
    completed_at: datetime | None
    status: str
    row_count: int
    duplicate_count: int
    error: str | None


class RecordReceipt(BaseModel):
    id: UUID
    site_id: str
    received_at: datetime
    status: str
    received_count: int
    expected_count: int
    error: str | None


class SubmissionResults(Page[dict[str, Any]]):
    status: str


class SubmissionDetail(Submission, Page[dict[str, Any]]):
    pass


class Record(BaseModel):
    id: UUID
    site_id: str
    local_patient_id: str
    status: str
    first_received_at: datetime
    latest_received_at: datetime
    content_changed_at: datetime


class Patient(BaseModel):
    id: UUID
    first_received_at: datetime
    latest_received_at: datetime
    hospital_count: int


class PatientDetail(Patient):
    members: list[Record]


class Assessment(BaseModel):
    candidate_patient_id: UUID
    candidate_record_id: UUID
    score: int
    evidence: Any
    scoring_version: str


class RecordVersion(BaseModel):
    id: UUID
    received_at: datetime
    submission_id: UUID
    token_version: str
    key_id: str
    token_count: int
    active_for_matching: bool
    assessments: list[Assessment]


class Review(BaseModel):
    id: UUID
    reason: str
    created_at: datetime
    record: Record


class ReviewDetail(BaseModel):
    id: UUID
    reason: str
    status: str
    record: Record
    assessments: list[Assessment]


class Health(BaseModel):
    status: str


class Recipient(BaseModel):
    site_id: str
    status: str


class OutgoingRequest(BaseModel):
    id: UUID
    patient_id: str
    created_at: datetime
    recipients: list[Recipient]


class IncomingRequest(BaseModel):
    id: UUID
    patient_id: str
    requester_site: str
    created_at: datetime
    status: str


class Links(BaseModel):
    patient_id: str
    status: str
    linked_hospitals: list[str]
    latest_request: OutgoingRequest | None


class SignedDelivery(SignedEnvelope):
    site_id: str
    patient_id: str


class LegacyDelivery(BaseModel):
    request_id: UUID
    site_id: str
    patient_id: str
    algorithm: str
    encrypted_key: str
    nonce: str
    ciphertext: str


class InformationListing(BaseModel):
    outgoing: list[OutgoingRequest]
    incoming: list[IncomingRequest]
    deliveries: list[SignedDelivery | LegacyDelivery]
    incoming_total: int
    outgoing_total: int
    incoming_offset: int
    outgoing_offset: int
    limit: int


class IncomingDetail(IncomingRequest):
    direction: str


class OutgoingDetail(OutgoingRequest):
    direction: str
