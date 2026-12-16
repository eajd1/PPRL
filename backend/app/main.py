"""Hospital-local processing API with explicit token-only broker delivery."""
from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import re
import threading
import uuid
import zipfile
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated

from fastapi import BackgroundTasks, FastAPI, File, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr
from src.hospital import pipeline, broker_client, cleaning, information_crypto, information_response, information_delivery, database
from src.hospital import response_contracts as contract

RUNTIME = Path(os.environ.get("PPRL_RUNTIME_DIR", Path(__file__).resolve().parents[1] / "runtime")).resolve()
MAX_FILES = 20
MAX_BYTES = 10 * 1024 * 1024
PROCESSING_SLOTS = threading.Semaphore(2)
TERMINAL = {"success", "partial_success", "failure"}
SETTLED = TERMINAL | {"awaiting_review"}
JOB_LOCKS: dict[str, threading.RLock] = {}
JOB_LOCKS_GUARD = threading.Lock()


def job_lock(job_id):
    with JOB_LOCKS_GUARD:
        return JOB_LOCKS.setdefault(job_id, threading.RLock())


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def save_job(job: dict) -> None:
    directory = RUNTIME / job["job_id"]
    directory.mkdir(parents=True, exist_ok=True)
    temporary = directory / "job.tmp"
    temporary.write_text(json.dumps(job, indent=2), encoding="utf-8")
    temporary.replace(directory / "job.json")


@asynccontextmanager
async def lifespan(app: FastAPI):
    pipeline.validate_configuration()
    interval = float(os.environ.get("PPRL_POLL_INTERVAL_SECONDS", "5"))
    if not 0 < interval < float("inf"):
        raise ValueError("Polling interval must be a finite positive number")
    if os.environ.get("PPRL_BROKER_URL"):
        configured_sites = json.loads(os.environ.get("PPRL_BROKER_CREDENTIALS", "{}"))
        sites = [os.environ["HOSPITAL_ID"]] if os.environ.get("HOSPITAL_ID") else configured_sites
        if os.environ.get("PPRL_ENFORCE_HOSPITAL_ID") and set(configured_sites) != set(sites):
            raise ValueError("Configure only this hospital's broker credential")
        for site in sites:
            if site not in configured_sites:
                raise ValueError(f"Missing broker credential for hospital {site}")
            broker_client.tls_context(site)
    RUNTIME.mkdir(parents=True, exist_ok=True)
    app.state.hospital_store = database.configured_store()
    if os.environ.get("PPRL_E2EE_MODE", "legacy") == "secured":
        from src.hospital import secure_information
        secure_information.validate_local_configuration(os.environ.get("HOSPITAL_ID", ""), app.state.hospital_store)
    if re.fullmatch(r"[0-9]+", os.environ.get("HOSPITAL_ID", "")):
        information_delivery.import_received(RUNTIME, os.environ["HOSPITAL_ID"], app.state.hospital_store)
    # An interrupted local process cannot resume in-memory background work.
    for manifest in RUNTIME.glob("*/job.json"):
        job = json.loads(manifest.read_text(encoding="utf-8"))
        if job["status"] not in SETTLED:
            for item in job["files"]:
                if item["status"] in {"queued", "processing"}:
                    if item.get("_preparation"):
                        item.update(status="awaiting_review", review_error="Token generation was interrupted. Review and continue again.")
                    else:
                        item.update(status="failure", error="Processing was interrupted. Upload this file again.")
                    if item.get("_hospital_upload_id") and app.state.hospital_store:
                        app.state.hospital_store.mark(item["_hospital_upload_id"], item["status"])
            finish_job(job)
    stop = threading.Event()
    worker = threading.Thread(target=information_retry_loop, args=(stop,), daemon=True)
    worker.start()
    try:
        yield
    finally:
        stop.set()
        worker.join(timeout=16)
        if app.state.hospital_store:
            app.state.hospital_store.close()
        app.state.hospital_store = None


app = FastAPI(title="Hospital PPRL API", version="1.0.0", lifespan=lifespan)


@app.middleware("http")
async def no_cache(request, call_next):
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


def read_job(job_id: str) -> dict:
    if not re.fullmatch(r"[0-9a-f]{32}", job_id):
        raise HTTPException(404, "Job not found")
    path = RUNTIME / job_id / "job.json"
    if not path.is_file():
        raise HTTPException(404, "Job not found")
    return json.loads(path.read_text(encoding="utf-8"))


def find_item(job_id: str, file_id: str) -> tuple[dict, dict]:
    job = read_job(job_id)
    for item in job["files"]:
        if item["file_id"] == file_id:
            return job, item
    raise HTTPException(404, "File not found")


def artifact_path(job: dict, item: dict, kind: str) -> Path:
    if item["status"] == "awaiting_review" or (item["status"] == "processing" and item.get("_preparation")):
        raise HTTPException(409, "Resolve consolidation conflicts before downloading tokens or sending to the broker")
    if item["status"] != "success" or kind not in item.get("artifacts", {}):
        raise HTTPException(404, "Output not available")
    root = RUNTIME / job["job_id"]
    path = (root / item["artifacts"][kind]).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise HTTPException(404, "Output not available")
    return path


def public_job(job: dict) -> dict:
    result = {k: v for k, v in job.items() if k != "files"}
    result["files"] = []
    for item in job["files"]:
        visible = {k: v for k, v in item.items()
                   if k not in {"input_path", "artifacts"} and not k.startswith("_")}
        base = f"/api/jobs/{job['job_id']}/files/{item['file_id']}"
        if item["status"] == "success":
            visible["downloads"] = {kind: f"{base}/download/{kind}" for kind in item["artifacts"]}
            visible["preview_url"] = f"{base}/preview"
            visible["broker_delivery"] = broker_client.read_delivery(RUNTIME / job["job_id"] / "files" / item["file_id"] / "broker_delivery.json")
        result["files"].append(visible)
    return result


def finish_job(job: dict) -> None:
    succeeded = sum(item["status"] == "success" for item in job["files"])
    failed = sum(item["status"] == "failure" for item in job["files"])
    waiting = sum(item["status"] == "awaiting_review" for item in job["files"])
    busy = any(item["status"] in {"queued", "processing"} for item in job["files"])
    status = "processing" if busy else "awaiting_review" if waiting else (
        "success" if succeeded == len(job["files"]) else "partial_success" if succeeded else "failure")
    job.update(successful_files=succeeded, failed_files=failed,
               awaiting_review_files=waiting, status=status)
    if status in TERMINAL:
        job["finished_at"] = now()
    else:
        job.pop("finished_at", None)
    save_job(job)


def storage_context(job, item):
    store = getattr(app.state, "hospital_store", None)
    if store is not None:
        item["_hospital_upload_id"] = store.register_upload(
            job["job_id"], item["file_id"], RUNTIME / job["job_id"] / item["input_path"])
    return store, item.get("_hospital_upload_id")


def mark_storage_failure(item, status="failure"):
    store = getattr(app.state, "hospital_store", None)
    if store is not None and item.get("_hospital_upload_id"):
        try:
            store.mark(item["_hospital_upload_id"], status)
        except database.HospitalStorageError:
            pass
        if item.get("hospital_storage"):
            item["hospital_storage"] = {**item["hospital_storage"], "status": status}


def process_job(job_id: str) -> None:
    with PROCESSING_SLOTS, job_lock(job_id):
        job = read_job(job_id)
        job["status"] = "processing"
        save_job(job)
        for item in job["files"]:
            if item["status"] == "failure":
                continue
            item["status"] = "processing"
            save_job(job)
            root = RUNTIME / job_id
            try:
                store, upload_id = storage_context(job, item)
                if store is not None:
                    store.mark(upload_id, "processing")
                result = pipeline.process_file(root / item["input_path"], root / "files" / item["file_id"] / "output",
                                               hospital_store=store, upload_id=upload_id)
                if result.get("hospital_storage"):
                    item["hospital_storage"] = result["hospital_storage"]
                if result["status"] == "awaiting_review":
                    review_bytes = Path(result["conflicts_file"]).read_bytes()
                    item.update(status="awaiting_review", hospital_id=result["hospital_id"],
                                input_rows=result["input_rows"], patients=result["patient_linkage_rows"],
                                conflict_patients=result["conflict_patients"], conflict_fields=result["conflict_fields"],
                                _preparation=result,
                                _review_revision=hashlib.sha256(review_bytes).hexdigest())
                    save_job(job)
                    continue
                report = json.loads(Path(result["report_file"]).read_text(encoding="utf-8"))
                item.update(status="success", hospital_id=result["hospital_id"],
                            input_rows=result["input_rows"], cleaned_rows=result["cleaned_visit_rows"],
                            patients=result["patient_linkage_rows"], tokens_generated=result["tokens_generated"],
                            patients_with_no_tokens=result["patients_with_no_tokens"],
                            duplicates_removed=result["exact_duplicates_removed"],
                            rejected_rows=result["identity_rows_rejected"],
                            invalid_values=report["invalid_values_replaced_with_blank"],
                            token_version=result["token_version"], key_id=result["key_id"])
                item["artifacts"] = {
                    "tokens": str(Path(result["token_file"]).relative_to(root)),
                    "token_report": str(Path(result["token_report_file"]).relative_to(root)),
                    "cleaning_report": str(Path(result["report_file"]).relative_to(root)),
                }
            except database.HospitalStorageError:
                item.update(status="failure", error="Hospital data could not be saved. Check the hospital database and upload this file again.")
                mark_storage_failure(item)
            except ValueError as exc:
                message = str(exc).replace(str(root), "job folder")
                item.update(status="failure", error=message[:800])
                mark_storage_failure(item)
            except Exception:
                item.update(status="failure", error="This file could not be processed. Check its format and retry.")
                mark_storage_failure(item)
            save_job(job)
        finish_job(job)


class ConflictDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    local_patient_id: StrictStr
    field: StrictStr
    value: StrictStr


class ResolutionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: StrictStr
    decisions: list[ConflictDecision]


def read_review(item):
    preparation = item.get("_preparation")
    if not preparation:
        raise HTTPException(404, "No consolidation review exists for this file")
    path = Path(preparation["conflicts_file"])
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != item["_review_revision"]:
        raise HTTPException(409, "Review data changed. Re-upload the file to prepare a new review")
    return json.loads(data)


@app.get("/api/jobs/{job_id}/files/{file_id}/consolidation-conflicts", responses={200: {"model": contract.ConflictReview}})
def consolidation_conflicts(job_id: str, file_id: str, offset: int = Query(0, ge=0),
                            limit: int = Query(20, ge=1, le=100)):
    job, item = find_item(job_id, file_id)
    review = read_review(item)
    return {"hospital_id": review["hospital_id"], "patients": review["patients"][offset:offset+limit],
            "total": len(review["patients"]), "offset": offset, "limit": limit,
            "revision": item["_review_revision"], "status": item["status"],
            "saved_decisions": item.get("_resolution_choices", {})}


def resume_tokenisation(job_id, file_id):
    with PROCESSING_SLOTS, job_lock(job_id):
        job, item = find_item(job_id, file_id)
        if item["status"] != "processing" or not item.get("_resolution_choices"):
            return
        root = RUNTIME / job_id
        # Keep the retry directory short: deeply nested Windows runtimes can
        # otherwise exceed the filesystem's path limit during CSV output.
        destination = root / "files" / file_id / f"r_{uuid.uuid4().hex[:16]}"
        try:
            store, upload_id = storage_context(job, item)
            if store is not None:
                # Also imports preparations made before database storage was enabled.
                store.save_prepared(upload_id, item["_preparation"])
            result = pipeline.finalize_file(item["_preparation"], destination,
                                            resolutions=item["_resolution_choices"],
                                            hospital_store=store, upload_id=upload_id)
            if result.get("hospital_storage"):
                item["hospital_storage"] = result["hospital_storage"]
            report = json.loads(Path(result["report_file"]).read_text(encoding="utf-8"))
            item.update(status="success", hospital_id=result["hospital_id"],
                        input_rows=result["input_rows"], cleaned_rows=result["cleaned_visit_rows"],
                        patients=result["patient_linkage_rows"], tokens_generated=result["tokens_generated"],
                        patients_with_no_tokens=result["patients_with_no_tokens"],
                        duplicates_removed=result["exact_duplicates_removed"], rejected_rows=result["identity_rows_rejected"],
                        invalid_values=report["invalid_values_replaced_with_blank"],
                        token_version=result["token_version"], key_id=result["key_id"],
                        resolved_conflict_fields=result["resolved_conflict_fields"], resolved_at=now())
            item["artifacts"] = {"tokens": str(Path(result["token_file"]).relative_to(root)),
                                 "token_report": str(Path(result["token_report_file"]).relative_to(root)),
                                 "cleaning_report": str(Path(result["report_file"]).relative_to(root))}
            item.pop("review_error", None)
        except Exception:
            # The original preparation and decisions remain available for retry.
            item.update(status="awaiting_review", review_error="Token generation or local data storage failed. Your review choices are saved. Check configuration and try again.")
            mark_storage_failure(item, "awaiting_review")
        finish_job(job)


@app.post("/api/jobs/{job_id}/files/{file_id}/consolidation-resolutions", status_code=202,
          responses={202: {"model": contract.Job}})
def consolidation_resolutions(job_id: str, file_id: str, body: ResolutionRequest,
                              background_tasks: BackgroundTasks):
    with job_lock(job_id):
        job, item = find_item(job_id, file_id)
        review = read_review(item)
        if body.revision != item["_review_revision"]:
            raise HTTPException(409, "This review is out of date. Reopen the review dialog")
        resolutions = {}
        for decision in body.decisions:
            fields = resolutions.setdefault(decision.local_patient_id, {})
            if decision.field in fields:
                raise HTTPException(422, "Each conflicting field can be confirmed only once")
            fields[decision.field] = decision.value
        try:
            cleaning.validate_patient_resolutions(review["patients"], resolutions)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        if item["status"] in {"success", "processing"}:
            if resolutions != item.get("_resolution_choices"):
                raise HTTPException(409, "Different decisions have already been submitted")
            return public_job(job)
        if item["status"] != "awaiting_review":
            raise HTTPException(409, "This file is not waiting for consolidation review")
        item.update(status="processing", _resolution_choices=resolutions)
        item.pop("review_error", None)
        finish_job(job)
        background_tasks.add_task(resume_tokenisation, job_id, file_id)
        return public_job(job)


class AdapterHealthResponse(BaseModel):
    status: str
    token_version: str
    key_id: str
    max_files: int
    max_file_bytes: int
    hospital_database: str


class ConnectivityResponse(BaseModel):
    broker: str


class PendingResponse(BaseModel):
    status: str


class CreatedInformationRequest(BaseModel):
    id: uuid.UUID
    recipient_count: int


@app.get("/api/health", response_model=AdapterHealthResponse)
def health():
    store = getattr(app.state, "hospital_store", None)
    if store is not None:
        try:
            store.check()
        except database.HospitalStorageError:
            raise HTTPException(503, "Hospital database is unavailable") from None
    return {"status": "ok", "token_version": pipeline.tokens.TOKEN_SCHEME_VERSION,
            "key_id": pipeline.tokens.TOKEN_KEY_ID, "max_files": MAX_FILES, "max_file_bytes": MAX_BYTES,
            "hospital_database": "connected" if store is not None else "not_configured"}


@app.get("/api/connectivity", response_model=ConnectivityResponse)
def connectivity():
    """Check the authenticated outbound broker path without returning broker data."""
    broker_client.information_request(information_site(), "GET", "?limit=1")
    return {"broker": "connected"}


@app.post("/api/jobs", status_code=202, responses={202: {"model": contract.Job}})
async def create_job(background_tasks: BackgroundTasks, files: Annotated[list[UploadFile], File()]):
    if not 1 <= len(files) <= MAX_FILES:
        for upload in files:
            await upload.close()
        raise HTTPException(422, f"Choose between 1 and {MAX_FILES} CSV files")
    job = {"job_id": uuid.uuid4().hex, "status": "queued", "created_at": now(),
           "successful_files": 0, "failed_files": 0, "files": []}
    root = RUNTIME / job["job_id"]
    for index, upload in enumerate(files, start=1):
        name = upload.filename or ""
        item = {"file_id": f"{index:03d}", "filename": name, "status": "queued"}
        job["files"].append(item)
        path = None
        try:
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._ -]{0,119}\.csv", name, flags=re.I):
                raise ValueError("Choose a .csv file with a simple filename (letters, digits, spaces, dots, underscores or hyphens).")
            path = root / "files" / item["file_id"] / "input" / name
            path.parent.mkdir(parents=True, exist_ok=True)
            size = 0
            with path.open("wb") as destination:
                while chunk := await upload.read(1024 * 1024):
                    size += len(chunk)
                    if size > MAX_BYTES:
                        raise ValueError("This file exceeds the 10 MB limit.")
                    destination.write(chunk)
            if not size:
                raise ValueError("This file is empty.")
            item.update(input_path=str(path.relative_to(root)), size_bytes=size)
            store, upload_id = storage_context(job, item)
            if store is not None:
                item["hospital_storage"] = {"status": "uploaded"}
        except database.HospitalStorageError:
            item.update(status="failure", error="Hospital data could not be saved. Check the hospital database and upload this file again.")
        except ValueError as exc:
            item.update(status="failure", error=str(exc))
            # Remove any partial upload; it is never processed.
            if path is not None and path.is_relative_to(root / "files" / item["file_id"]) and path.is_file():
                path.unlink()
        finally:
            await upload.close()
    save_job(job)
    if any(item["status"] == "queued" for item in job["files"]):
        background_tasks.add_task(process_job, job["job_id"])
    else:
        finish_job(job)
    return public_job(job)


class PatientRecordInput(BaseModel):
    """One hospital-local patient observation; all values remain local."""
    model_config = ConfigDict(extra="forbid")
    local_patient_id: StrictStr = Field(min_length=1, max_length=128)
    hospital_id: StrictStr | None = None
    first_name: StrictStr = ""
    middle_name: StrictStr = ""
    last_name: StrictStr = ""
    date_of_birth: StrictStr = ""
    sex: StrictStr = ""
    postcode: StrictStr = ""
    phone: StrictStr = ""
    email: StrictStr = ""
    fake_medicare_id: StrictStr = ""
    private_healthcare: StrictStr = ""
    clinical_fields: dict[StrictStr, StrictStr] = Field(default_factory=dict, max_length=100)


@app.post("/api/patients", status_code=202, responses={202: {"model": contract.Job}})
async def submit_patient_record(body: PatientRecordInput, background_tasks: BackgroundTasks):
    """Queue one JSON record through the same local pipeline as a CSV upload."""
    site = os.environ.get("HOSPITAL_ID", "")
    if not re.fullmatch(r"[0-9]{1,120}", site, flags=re.ASCII):
        raise HTTPException(503, "A numeric hospital identity is required")
    if body.hospital_id is not None and body.hospital_id != site:
        raise HTTPException(403, "Patient hospital identity does not match this adapter")
    if not body.local_patient_id.strip() or any(c in body.local_patient_id for c in "\r\n\x00"):
        raise HTTPException(422, "A nonblank local patient ID without control characters is required")
    reserved = set(cleaning.REQUIRED_COLUMNS)
    for key, value in body.clinical_fields.items():
        if (not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", key, flags=re.ASCII)
                or cleaning.normalise_header(key) in reserved or len(value) > 10000 or "\x00" in value):
            raise HTTPException(422, "Invalid clinical field name or value")
    record = body.model_dump(exclude={"clinical_fields", "hospital_id"})
    if any(len(value) > 10000 or "\x00" in value for value in record.values()):
        raise HTTPException(422, "Patient field is too long or contains a null character")
    record = {"hospital_id": site, **record, **body.clinical_fields}
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=list(record))
    writer.writeheader()
    writer.writerow(record)
    payload = output.getvalue().encode("utf-8")
    if len(payload) > MAX_BYTES:
        raise HTTPException(413, "Patient record exceeds the upload size limit")
    upload = UploadFile(file=io.BytesIO(payload), filename=f"hospital{site}.csv")
    return await create_job(background_tasks, [upload])


@app.get("/api/jobs/{job_id}", responses={200: {"model": contract.Job}})
def get_job(job_id: str):
    return public_job(read_job(job_id))


@app.get("/api/jobs/{job_id}/files/{file_id}/preview", responses={200: {"model": contract.Preview}})
def preview(job_id: str, file_id: str, offset: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=100)):
    job, item = find_item(job_id, file_id)
    path = artifact_path(job, item, "tokens")
    with path.open(newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        columns = reader.fieldnames or []
        rows = []
        for index, row in enumerate(reader):
            if index < offset:
                continue
            if len(rows) >= limit:
                break
            rows.append(row)
    return {"columns": columns, "rows": rows, "offset": offset,
            "limit": limit, "total_rows": item["patients"]}


@app.get("/api/jobs/{job_id}/files/{file_id}/download/{kind}", response_class=FileResponse,
         responses={200: {"content": {"text/csv": {}, "application/json": {}}}})
def download(job_id: str, file_id: str, kind: str):
    job, item = find_item(job_id, file_id)
    path = artifact_path(job, item, kind)
    return FileResponse(path, filename=path.name,
                        media_type="text/csv" if kind == "tokens" else "application/json")


@app.get("/api/jobs/{job_id}/download", response_class=FileResponse,
         responses={200: {"content": {"application/zip": {}}}})
def download_all(job_id: str):
    job = read_job(job_id)
    if job["status"] not in SETTLED:
        raise HTTPException(409, "This job is still processing")
    successful = [item for item in job["files"] if item["status"] == "success"]
    if not successful:
        raise HTTPException(404, "No token files were generated")
    archive_path = RUNTIME / job_id / "all_tokens.zip"
    # A batch ZIP requested while another file awaits review must not remain
    # cached after that file is confirmed and produces its own tokens.
    temporary = archive_path.with_name(f"archive_{uuid.uuid4().hex}.tmp")
    try:
        with zipfile.ZipFile(temporary, "w", zipfile.ZIP_DEFLATED) as archive:
            for item in successful:
                path = artifact_path(job, item, "tokens")
                archive.write(path, arcname=f"{item['file_id']}_{path.name}")
        temporary.replace(archive_path)
    finally:
        temporary.unlink(missing_ok=True)
    return FileResponse(archive_path, media_type="application/zip",
                        filename=f"tokens_{job_id[:8]}.zip")


@app.post("/api/jobs/{job_id}/files/{file_id}/broker-submission", responses={200: {"model": contract.Delivery}})
def send_to_broker(job_id: str, file_id: str):
    job, item = find_item(job_id, file_id)
    path = artifact_path(job, item, "tokens")
    delivery_path = RUNTIME / job_id / "files" / file_id / "broker_delivery.json"
    return broker_client.queue_send(path, delivery_path, item["hospital_id"], item["filename"])


@app.get("/api/jobs/{job_id}/files/{file_id}/broker-results", responses={200: {"model": contract.DeliveryResults}})
def broker_results(job_id: str, file_id: str, offset: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=100)):
    job, item = find_item(job_id, file_id)
    artifact_path(job, item, "tokens")
    return broker_client.results(RUNTIME / job_id / "files" / file_id / "broker_delivery.json", item["hospital_id"], offset, limit)


def information_site():
    site = os.environ.get("HOSPITAL_ID", "")
    if not re.fullmatch(r"[0-9]+", site):
        raise HTTPException(503, "Set HOSPITAL_ID to use patient information requests")
    return site


class LocalPatientSearch(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    patient_id: StrictStr = Field(min_length=1, max_length=200)
    offset: StrictInt = Field(default=0, ge=0)
    limit: StrictInt = Field(default=20, ge=1, le=100)


@app.post("/api/patients/lookup", responses={200: {"model": contract.LocalPatient}})
def local_patient_lookup(body: LocalPatientSearch):
    # The client cannot select another hospital or put patient IDs in access logs.
    site = os.environ.get("HOSPITAL_ID", "")
    if not re.fullmatch(r"[0-9]+", site):
        raise HTTPException(503, "Set HOSPITAL_ID in this backend's environment to search its hospital database")
    store = getattr(app.state, "hospital_store", None)
    if store is None:
        raise HTTPException(503, "Hospital database is not configured")
    if store.hospital_id and store.hospital_id != site:
        raise HTTPException(503, "Hospital identity changed. Restart this backend with its correct configuration")
    try:
        patient = store.get_patient(site, body.patient_id, offset=body.offset, limit=body.limit)
    except database.HospitalStorageError:
        raise HTTPException(503, "Hospital database is unavailable. Try again later") from None
    if patient is None:
        raise HTTPException(404, "Patient not found in this hospital's saved uploads")
    return patient


def information_file(kind, request_id, site):
    request_id = str(uuid.UUID(str(request_id)))
    if not re.fullmatch(r"[0-9]+", str(site)):
        raise ValueError("Invalid hospital identity")
    return RUNTIME / "information" / kind / f"{request_id}_{site}.json"


def save_information(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    temporary.replace(path)


def check_outbox_protocol(item):
    """Never send or silently accept an outbox item from another protocol."""
    envelope = item.get("envelope")
    if not isinstance(envelope, dict):
        raise ValueError("Invalid outbox envelope")
    if os.environ.get("PPRL_E2EE_MODE", "legacy") == "secured":
        from src.envelope_schema import SignedEnvelope
        SignedEnvelope.model_validate(envelope)
    elif "version" in envelope:
        raise ValueError("Signed outbox item requires secured mode")


def retry_information_responses():
    site = information_site()
    directory = RUNTIME / "information" / "outbox"
    for path in directory.glob("*.json"):
        try:
            rid = str(uuid.UUID(path.stem.split('_')[0]))
            with job_lock(rid):
                if not path.exists():
                    continue
                item = json.loads(path.read_text(encoding="utf-8"))
                check_outbox_protocol(item)
                result = broker_client.information_request(site, "POST", f"/{uuid.UUID(item['request_id'])}/response", item["envelope"])
                store = getattr(app.state, "hospital_store", None)
                if store:
                    store.information_response_status(site, item['request_id'],
                        "received" if result.get("status") == "received" else "awaiting_receipt")
                if result.get("status") == "received":
                    path.unlink(missing_ok=True)
        except (HTTPException, OSError, ValueError, KeyError, database.HospitalStorageError):
            continue


def information_retry_loop(stop):
    interval = float(os.environ.get("PPRL_POLL_INTERVAL_SECONDS", "5"))
    while not stop.is_set():
        try:
            retry_information_responses()
            site = information_site()
            data = broker_client.information_request(site, "GET", "?limit=1")
            information_delivery.receive(data, site, RUNTIME, getattr(app.state, "hospital_store", None),
                                         broker_client.information_request, save_information)
        except (HTTPException, OSError, ValueError, database.HospitalStorageError):
            pass
        stop.wait(interval)


class PatientInformationSearch(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    patient_id: StrictStr = Field(min_length=1, max_length=200)


class PatientInformationNote(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    note: StrictStr


@app.get("/api/information-requests", responses={200: {"model": contract.InformationList}})
def information_requests(incoming_offset: int = Query(0, ge=0), outgoing_offset: int = Query(0, ge=0),
                         limit: int = Query(10, ge=1, le=50), incoming_history: bool = Query(False)):
    site = information_site()
    suffix = f"?incoming_offset={incoming_offset}&outgoing_offset={outgoing_offset}&limit={limit}&incoming_history={str(incoming_history).lower()}"
    data = broker_client.information_request(site, "GET", suffix)
    data = information_delivery.receive(data, site, RUNTIME, getattr(app.state, "hospital_store", None),
                                        broker_client.information_request, save_information)
    for item in data["outgoing"]:
        store = getattr(app.state, "hospital_store", None)
        try:
            rows = store.information_history(site, "received", request_id=item["id"])["items"] if store else []
        except database.HospitalStorageError:
            raise HTTPException(503, "Hospital response history is unavailable") from None
        archived_by_peer = {row["peer_site"]: row for row in rows}
        for recipient in item["recipients"]:
            archived = archived_by_peer.get(str(recipient["site_id"]))
            if archived:
                recipient["has_response"] = True
                recipient["status"] = "received"
                recipient["sender_authentication"] = archived["sender_authentication"]
                if "schema" not in archived["payload"] and "note" in archived["payload"]:
                    recipient["note"] = archived["payload"]["note"]
                continue
            path = information_file("received", item["id"], recipient["site_id"])
            if path.exists():
                try:
                    saved = json.loads(path.read_text(encoding="utf-8"))
                    recipient["has_response"] = True
                    if "note" in saved:
                        recipient["note"] = saved["note"]
                    recipient["sender_authentication"] = "unverified_or_legacy"
                    recipient["status"] = "received"
                except (OSError, ValueError, KeyError):
                    pass
    for item in data["incoming"]:
        item["sending"] = item.get("status", "waiting") == "waiting" and information_file("outbox", item["id"], site).exists()
        store = getattr(app.state, "hospital_store", None)
        if store:
            archived = store.information_history(site, "sent", request_id=item["id"])["items"]
            if archived:
                item["sent_history_id"] = archived[0]["id"]
    return data


@app.post("/api/information-requests", status_code=201, response_model=CreatedInformationRequest)
def create_information_request(body: PatientInformationSearch):
    site = information_site()
    if os.environ.get("PPRL_E2EE_MODE", "legacy") != "secured":
        return broker_client.information_request(site, "POST", "", body.model_dump())
    store = getattr(app.state, "hospital_store", None)
    if store is None:
        raise HTTPException(503, "Secure requests require persistent local storage")
    links = broker_client.information_request(site, "POST", "/links", body.model_dump())
    created = broker_client.information_request(site, "POST", "", body.model_dump())
    detail = broker_client.information_request(site, "GET", f"/{created['id']}")
    recipients = [str(item["site_id"]) for item in detail.get("recipients", [])]
    if (detail.get("direction") != "outgoing" or detail.get("patient_id") != body.patient_id
            or set(recipients) != set(links.get("linked_hospitals", [])) or len(recipients) != created["recipient_count"]):
        raise HTTPException(409, "Linked hospital list changed; create a new request")
    try:
        store.save_outgoing_request_binding(site, created["id"], body.patient_id, recipients)
    except (ValueError, database.HospitalStorageError):
        raise HTTPException(503, "Could not save local request binding") from None
    return created


@app.post("/api/information-requests/links", responses={200: {"model": contract.Links}})
def patient_information_links(body: PatientInformationSearch):
    return broker_client.information_request(information_site(), "POST", "/links", body.model_dump())


@app.post("/api/information-requests/{request_id}/response", response_model=PendingResponse)
def respond_information_request(request_id: uuid.UUID, body: PatientInformationNote):
    site = information_site()
    note = body.note.strip()
    if not note or len(note) > 10000:
        raise HTTPException(422, "Note must contain 1 to 10000 characters")
    path = information_file("outbox", request_id, site)
    digest = hashlib.sha256(note.encode("utf-8")).hexdigest()
    with job_lock(str(request_id)):
        if path.exists():
            existing = json.loads(path.read_text(encoding="utf-8"))
            try:
                check_outbox_protocol(existing)
            except ValueError:
                raise HTTPException(409, "Pending response requires a different explicitly configured E2EE mode") from None
            if existing.get("note_digest") != digest:
                raise HTTPException(409, "A response is already pending")
        else:
            request = incoming_information(request_id, site)
            try:
                if os.environ.get("PPRL_E2EE_MODE", "legacy") == "secured":
                    from src.hospital import secure_information
                    envelope = secure_information.encrypt_response(note, str(request_id), site,
                        str(request["requester_site"]), getattr(app.state, "hospital_store", None))
                else:
                    envelope = information_crypto.encrypt_note(note, str(request_id), site, str(request["requester_site"]))
            except (OSError, ValueError):
                raise HTTPException(503, "Response could not be encrypted. Check this hospital's encryption-key bundle") from None
            archive_information_response(site, "sent", request_id, request["requester_site"], request["patient_id"],
                                         {"note": note}, "queued", digest)
            save_information(path, {"request_id": str(request_id), "note_digest": digest,
                "envelope": envelope})
        retry_information_responses()
    return {"status": "pending"}



class PatientInformationSelection(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    revision: StrictStr = Field(min_length=64, max_length=64)
    fields: list[StrictStr] = Field(default_factory=list, max_length=10)
    visit_ids: list[StrictStr] = Field(default_factory=list, max_length=100)
    note: StrictStr = Field(default="", max_length=2000)


def incoming_information(request_id, site):
    request = broker_client.information_request(site, "GET", f"/{request_id}")
    if request.get("direction") != "incoming":
        raise HTTPException(404, "Incoming request not found")
    if request.get("status") != "waiting":
        raise HTTPException(409, "This request has already been answered or is being delivered")
    return request


def response_patient(site, patient_id, **options):
    store = getattr(app.state, "hospital_store", None)
    if store is None:
        raise HTTPException(503, "Hospital database is not configured")
    if store.hospital_id and store.hospital_id != site:
        raise HTTPException(503, "Hospital identity changed. Restart this backend")
    try:
        patient = store.get_patient(site, patient_id, include_visit_ids=True, **options)
    except database.HospitalStorageError:
        raise HTTPException(503, "Hospital database is unavailable") from None
    if patient is None:
        raise HTTPException(404, "Patient not found in this hospital's saved uploads")
    return patient


@app.get("/api/information-requests/{request_id}", responses={200: {"model": contract.RequestDetail}})
def information_detail(request_id: uuid.UUID):
    site = information_site()
    result = broker_client.information_request(site, "GET", f"/{request_id}")
    if result.get("direction") == "outgoing":
        store = getattr(app.state, "hospital_store", None)
        saved_rows = store.information_history(site, "received", request_id=request_id)["items"] if store else []
        saved_by_peer = {item["peer_site"]: item for item in saved_rows}
        for recipient in result["recipients"]:
            archived = saved_by_peer.get(str(recipient["site_id"]))
            if archived:
                recipient["response"] = archived["payload"]
                recipient["sender_authentication"] = archived["sender_authentication"]
                recipient["status"] = "received"
            path = information_file("received", request_id, recipient["site_id"])
            if path.exists() and not archived:
                saved = json.loads(path.read_text(encoding="utf-8"))
                recipient["response"] = saved.get("payload", {"note": saved.get("note", "")})
                recipient.setdefault("sender_authentication", "unverified_or_legacy")
                recipient["status"] = "received"
            if recipient["status"] == "received" and "response" not in recipient:
                recipient["delivery_error"] = "Delivery was acknowledged previously, but this hospital has no saved copy in its current runtime/database. Check its original storage."
    else:
        store = getattr(app.state, "hospital_store", None)
        if store:
            archived = store.information_history(site, "sent", request_id=request_id)["items"]
            if archived:
                result["sent_response"] = archived[0]
    return result


@app.get("/api/information-requests/{request_id}/preview", responses={200: {"model": contract.InformationPreview}})
def preview_information_response(request_id: uuid.UUID, offset: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=50)):
    site = information_site()
    request = incoming_information(request_id, site)
    patient = response_patient(site, request["patient_id"], offset=offset, limit=limit)
    return {"request": request, **information_response.preview(patient)}


@app.post("/api/information-requests/{request_id}/selected-response", response_model=PendingResponse)
def send_selected_information(request_id: uuid.UUID, body: PatientInformationSelection):
    site = information_site()
    path = information_file("outbox", request_id, site)
    selection_digest = hashlib.sha256(json.dumps(body.model_dump(), sort_keys=True).encode()).hexdigest()
    with job_lock(str(request_id)):
        if path.exists():
            existing = json.loads(path.read_text(encoding="utf-8"))
            try:
                check_outbox_protocol(existing)
            except ValueError:
                raise HTTPException(409, "Pending response requires a different explicitly configured E2EE mode") from None
            if existing.get("selection_digest") != selection_digest:
                raise HTTPException(409, "A different response is already being delivered")
        else:
            request = incoming_information(request_id, site)
            store = getattr(app.state, "hospital_store", None)
            archived = store.information_history(site, "sent", request_id=request_id)["items"] if store else []
            if archived:
                if archived[0].get("selection_digest") != selection_digest:
                    raise HTTPException(409, "An approved response already exists. Retry the same selection")
                text = json.dumps(archived[0]["payload"], ensure_ascii=False)
            else:
                patient = response_patient(site, request["patient_id"])
                text = information_response.build_response(patient, body.fields, body.visit_ids, body.revision,
                    body.note, request_id, site, str(request["requester_site"]), now())
                archive_information_response(site, "sent", request_id, request["requester_site"], request["patient_id"],
                                             json.loads(text), "queued", selection_digest)
            try:
                if os.environ.get("PPRL_E2EE_MODE", "legacy") == "secured":
                    from src.hospital import secure_information
                    envelope = secure_information.encrypt_response(text, str(request_id), site,
                        str(request["requester_site"]), store)
                else:
                    envelope = information_crypto.encrypt_note(text, str(request_id), site, str(request["requester_site"]))
            except (OSError, ValueError):
                raise HTTPException(503, "Response could not be encrypted. Check this hospital's encryption-key bundle") from None
            save_information(path, {"request_id": str(request_id), "envelope": envelope, "selection_digest": selection_digest})
        retry_information_responses()
    return {"status": "pending"}


@app.post("/api/information-requests/{request_id}/decline", responses={200: {"model": contract.ExchangeStatus}})
def decline_information_request(request_id: uuid.UUID):
    site = information_site()
    with job_lock(str(request_id)):
        if information_file("outbox", request_id, site).exists():
            raise HTTPException(409, "A response is already being delivered")
        request = broker_client.information_request(site, "GET", f"/{request_id}")
        if request.get("direction") != "incoming":
            raise HTTPException(404, "Incoming request not found")
        result = broker_client.information_request(site, "POST", f"/{request_id}/decline")
        store = getattr(app.state, "hospital_store", None)
        archived = store.information_history(site, "sent", request_id=request_id)["items"] if store else []
        if archived:
            store.information_response_status(site, request_id, "declined")
        else:
            archive_information_response(site, "sent", request_id, request["requester_site"], request["patient_id"], {}, "declined")
        return result


def archive_information_response(site, direction, request_id, peer, patient_id, payload, status, digest=None):
    store = getattr(app.state, 'hospital_store', None)
    if not store:
        return
    try:
        store.save_information_response(site, direction, request_id, peer, patient_id, payload, status, digest)
    except (database.HospitalStorageError, ValueError):
        raise HTTPException(503, 'Response history could not be saved in the hospital database') from None


@app.get('/api/information-responses', responses={200: {"model": contract.HistoryPage}})
def response_history(direction: str = Query('received', pattern='^(received|sent)$'),
                     offset: int = Query(0, ge=0), limit: int = Query(10, ge=1, le=50)):
    site = information_site()
    store = getattr(app.state, 'hospital_store', None)
    if not store:
        raise HTTPException(503, 'Hospital database is not configured')
    try:
        result = store.information_history(site, direction, offset=offset, limit=limit)
        result['delivery_errors'] = information_delivery.read_errors(RUNTIME)
        return result
    except database.HospitalStorageError:
        raise HTTPException(503, 'Hospital response history is unavailable') from None


@app.get('/api/information-responses/{history_id}', responses={200: {"model": contract.HistoryDetail}})
def response_history_detail(history_id: str, direction: str = Query('received', pattern='^(received|sent)$')):
    site = information_site()
    if not re.fullmatch(r'[0-9a-f]{32}', history_id):
        raise HTTPException(404, 'Response not found')
    store = getattr(app.state, 'hospital_store', None)
    if not store:
        raise HTTPException(503, 'Hospital database is not configured')
    try:
        rows = store.information_history(site, direction, record_id=history_id)['items']
    except database.HospitalStorageError:
        raise HTTPException(503, 'Hospital response history is unavailable') from None
    if not rows:
        raise HTTPException(404, 'Response not found')
    return rows[0]
