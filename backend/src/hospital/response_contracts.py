"""Documentation-only schemas for adapter responses with variable fields."""

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict


class Extensible(BaseModel):
    model_config = ConfigDict(extra="allow")


class File(Extensible):
    file_id: str
    filename: str
    status: str


class Job(Extensible):
    job_id: str
    status: str
    created_at: datetime
    successful_files: int
    failed_files: int
    files: list[File]


class ConflictReview(BaseModel):
    hospital_id: str
    patients: list[dict[str, Any]]
    total: int
    offset: int
    limit: int
    revision: str
    status: str
    saved_decisions: dict[str, Any]


class Preview(BaseModel):
    columns: list[str]
    rows: list[dict[str, str]]
    total_rows: int
    offset: int
    limit: int


class Delivery(Extensible):
    status: str


class DeliveryResults(Extensible):
    delivery: Delivery
    items: list[dict[str, Any]]
    total: int
    offset: int
    limit: int


class LocalPatient(BaseModel):
    hospital_id: str
    local_patient_id: str
    revision: str
    details: dict[str, Any] | None
    details_status: str
    visit_total: int
    offset: int
    visits: list[dict[str, Any]]


class Visit(BaseModel):
    id: str
    fields: dict[str, str]


class InformationPreview(BaseModel):
    request: dict[str, Any]
    hospital_id: str
    local_patient_id: str
    details: dict[str, Any] | None
    revision: str
    details_status: str
    visit_total: int
    offset: int
    visits: list[Visit]


class HistoryItem(Extensible):
    id: str
    request_id: str
    peer_site: str
    local_patient_id: str
    recorded_at: datetime
    status: str
    direction: str
    sender_authentication: str | None = None


class HistoryDetail(HistoryItem):
    payload: dict[str, Any]
    selection_digest: str | None


class HistoryPage(BaseModel):
    items: list[HistoryItem]
    total: int
    offset: int
    limit: int
    delivery_errors: list[dict[str, Any]]


class Recipient(Extensible):
    site_id: str
    status: str


class Outgoing(Extensible):
    id: str
    patient_id: str
    created_at: datetime
    recipients: list[Recipient]


class Incoming(Extensible):
    id: str
    patient_id: str
    requester_site: str
    created_at: datetime
    status: str


class InformationList(BaseModel):
    outgoing: list[Outgoing]
    incoming: list[Incoming]
    incoming_total: int
    outgoing_total: int
    incoming_offset: int
    outgoing_offset: int
    limit: int
    delivery_errors: list[dict[str, Any]]


class ExchangeStatus(BaseModel):
    status: str


class Links(BaseModel):
    patient_id: str
    status: str
    linked_hospitals: list[str]
    latest_request: dict[str, Any] | None


class RequestDetail(Extensible):
    id: str
    patient_id: str
    direction: str
    created_at: datetime
