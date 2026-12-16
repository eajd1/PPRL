import csv
import io
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from src.hospital import cleaning, pipeline
from src.hospital.database import (HospitalStore, HospitalStorageError, Patient,
                                   PatientVersion, Upload, UploadVisit, Visit)


@pytest.fixture(autouse=True)
def test_token_label(monkeypatch):
    monkeypatch.setattr(pipeline.tokens, "TOKEN_KEY_ID", "local-test-key")


def csv_bytes(rows):
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=list(rows[0]))
    writer.writeheader()
    writer.writerows(rows)
    return output.getvalue().encode("utf-8")


def rows(site="2", patient="038", conflict=False, name="Ram"):
    base = dict(hospital_id=site, local_patient_id=patient, first_name=name,
                last_name="Pham", middle_name="Gard", date_of_birth="2011-03-09",
                sex="U", postcode="2363", email="test@example.com", phone="0477855754",
                fake_medicare_id="1537425047", private_healthcare="8101332077",
                visit_date="2026-01-01", admission_date="", discharge_date="",
                diagnosis_code="D1", treatment="Treatment A", note="Clinical note café")
    return [{**base, "first_name": value, "visit_date": f"2026-01-0{i}"}
            for i, value in enumerate([name, "Raymon", name, "Raymon"] if conflict else [name], 1)]


def source(tmp_path, data=None, directory="input"):
    folder = tmp_path / directory
    folder.mkdir(exist_ok=True)
    path = folder / "hospital2.csv"
    path.write_bytes(csv_bytes(data or rows()))
    return path


@pytest.fixture
def store(tmp_path):
    db = HospitalStore("sqlite:///" + str(tmp_path / "hospital.db"))
    yield db
    db.close()


def counts(store):
    with store.sessions() as db:
        return {model.__tablename__: db.scalar(select(func.count()).select_from(model))
                for model in [Upload, Patient, Visit, UploadVisit, PatientVersion]}


def test_review_stores_all_visits_before_confirming_patient(store, tmp_path):
    path = source(tmp_path, rows(conflict=True))
    upload = store.register_upload("a" * 32, "001", path)
    result = pipeline.process_file(path, tmp_path / "prepared", key=b"x" * 32,
                                   hospital_store=store, upload_id=upload)
    assert result["status"] == "awaiting_review"
    assert store.get_patient("2", "038")["details"] is None
    assert len(store.get_patient("2", "038")["visits"]) == 4
    assert counts(store) == dict(uploads=1, patients=1, patient_visits=4, upload_visits=4, patient_versions=1)
    with store.sessions() as db:
        assert db.get(Upload, upload).status == "awaiting_review"
    final = pipeline.finalize_file(result, tmp_path / "resolved", key=b"x" * 32,
                                  resolutions={"038": {"first_name": "ram"}},
                                  hospital_store=store, upload_id=upload)
    patient = store.get_patient("2", "038")
    assert patient["details"]["first_name"] == "ram"
    assert final["hospital_storage"] == dict(status="stored", patients=1, visit_rows=4)
    assert {v["first_name"] for v in patient["visits"]} == {"ram", "raymon"}
    assert patient["visits"][0]["diagnosis_code"] == "D1"
    assert patient["visits"][0]["note"] == "Clinical note café"


def test_duplicate_uploads_keep_history_without_duplicate_visits(store, tmp_path):
    path = source(tmp_path)
    for number in range(2):
        uid = store.register_upload(str(number) * 32, "001", path)
        assert store.register_upload(str(number) * 32, "001", path) == uid
        result = pipeline.process_file(path, tmp_path / f"out{number}", key=b"x" * 32,
                                       hospital_store=store, upload_id=uid)
        assert result["hospital_storage"]["status"] == "stored"
    assert counts(store) == dict(uploads=2, patients=1, patient_visits=1, upload_visits=2, patient_versions=2)


def test_same_local_id_in_different_hospitals_is_separate(store, tmp_path):
    for site, name in [("1", "Ram"), ("2", "Raymon")]:
        path = source(tmp_path, rows(site=site, name=name), directory=site)
        uid = store.register_upload(site * 32, "001", path)
        pipeline.process_file(path, tmp_path / f"out{site}", key=b"x" * 32,
                              hospital_store=store, upload_id=uid)
    assert counts(store)["patients"] == 2
    assert store.get_patient("1", "038")["details"]["first_name"] == "ram"
    assert store.get_patient("2", "038")["details"]["first_name"] == "raymon"
    assert store.get_patient("2", "38") is None


def test_invalid_visit_rolls_back_all_prepared_rows(store, tmp_path):
    path = source(tmp_path, rows(conflict=True))
    uid = store.register_upload("a" * 32, "001", path)
    prepared = pipeline.prepare_file(path, tmp_path / "out")
    values = list(csv.DictReader(Path(prepared["cleaned_file"]).open()))
    values[-1]["hospital_id"] = "3"
    Path(prepared["cleaned_file"]).write_bytes(csv_bytes(values))
    with pytest.raises(ValueError, match="Visit identity"):
        store.save_prepared(uid, prepared)
    assert counts(store) == dict(uploads=1, patients=0, patient_visits=0, upload_visits=0, patient_versions=0)


def test_source_cannot_change_under_saved_upload(store, tmp_path):
    path = source(tmp_path)
    uid = store.register_upload("a" * 32, "001", path)
    prepared = pipeline.prepare_file(path, tmp_path / "out")
    path.write_bytes(csv_bytes(rows(name="Changed")))
    with pytest.raises(ValueError, match="original upload changed"):
        store.register_upload("a" * 32, "001", path)
    with pytest.raises(ValueError, match="original upload changed"):
        store.save_prepared(uid, prepared)
    assert counts(store)["patients"] == 0


def test_older_review_cannot_replace_more_recent_patient_version(store, tmp_path):
    paths = [source(tmp_path, rows(name=name), directory=str(i)) for i, name in enumerate(["Old", "New"])]
    prepared = [pipeline.prepare_file(p, tmp_path / f"out{i}") for i, p in enumerate(paths)]
    uploads = [store.register_upload(str(i) * 32, "001", p) for i, p in enumerate(paths)]
    with store.sessions.begin() as db:
        for i, uid in enumerate(uploads):
            db.get(Upload, uid).received_at = datetime(2026, 1, i + 1, tzinfo=timezone.utc)
    for uid, summary in zip(uploads, prepared):
        store.save_prepared(uid, summary)
    store.confirm(uploads[1], prepared[1])
    store.confirm(uploads[0], prepared[0])
    assert store.get_patient("2", "038")["details"]["first_name"] == "new"
    assert counts(store)["patient_versions"] == 2


def test_hospital_bound_store_rejects_other_hospital(tmp_path):
    store = HospitalStore("sqlite:///" + str(tmp_path / "hospital.db"), hospital_id="hospital1")
    path = source(tmp_path)
    uid = store.register_upload("a" * 32, "001", path)
    prepared = pipeline.prepare_file(path, tmp_path / "out")
    with pytest.raises(ValueError, match="different hospital"):
        store.save_prepared(uid, prepared)
    with pytest.raises(ValueError, match="different hospital"):
        store.get_patient("2", "038")
    store.close()


@pytest.fixture
def hospital_app(tmp_path, monkeypatch):
    from app import main
    monkeypatch.setattr(main, "RUNTIME", tmp_path / "runtime")
    monkeypatch.setattr(pipeline, "validate_configuration", lambda: b"x" * 32)
    monkeypatch.setenv("HOSPITAL_DATABASE_URL", "sqlite:///" + str(tmp_path / "hospital.db"))
    monkeypatch.setenv("PPRL_BROKER_URL", "")
    monkeypatch.delenv("HOSPITAL_ID", raising=False)
    return main


def upload(client, conflict=False):
    response = client.post("/api/jobs", files=[("files", ("hospital2.csv", csv_bytes(rows(conflict=conflict)), "text/csv"))])
    assert response.status_code == 202
    jid = response.json()["job_id"]
    return jid, client.get(f"/api/jobs/{jid}").json()


def test_api_upload_and_health_with_hospital_database(hospital_app):
    with TestClient(hospital_app.app) as client:
        jid, job = upload(client)
        assert job["status"] == "success"
        assert job["files"][0]["hospital_storage"] == dict(status="stored", patients=1, visit_rows=1)
        assert all(value not in str(job) for value in ["Clinical note", "test@example.com", "1537425047"])
        assert client.get("/api/health").json()["hospital_database"] == "connected"
        store = hospital_app.app.state.hospital_store
        assert store.get_patient("2", "038")["visits"][0]["treatment"] == "Treatment A"
        assert client.get("/api/patients/038").status_code == 404


def test_individual_json_record_reuses_csv_pipeline(hospital_app, monkeypatch):
    monkeypatch.setenv("HOSPITAL_ID", "2")
    monkeypatch.setenv("PPRL_ENFORCE_HOSPITAL_ID", "2")
    data = rows()[0]
    record = {key: data[key] for key in cleaning.LINKAGE_COLUMNS}
    record.update(local_patient_id=data["local_patient_id"], hospital_id="2",
                  clinical_fields={key: data[key] for key in ("visit_date", "admission_date", "discharge_date",
                                                               "diagnosis_code", "treatment", "note")})
    with TestClient(hospital_app.app) as client:
        csv_job, _ = upload(client)
        response = client.post("/api/patients", json=record)
        assert response.status_code == 202, response.text
        json_job = response.json()["job_id"]
        status = client.get(f"/api/jobs/{json_job}").json()
        assert status["status"] == "success", status
        assert "Clinical note" not in response.text and "test@example.com" not in response.text
        def tokens(job_id):
            text = client.get(f"/api/jobs/{job_id}/files/001/download/tokens").text
            return next(csv.DictReader(io.StringIO(text)))
        assert tokens(csv_job) == tokens(json_job)
        patient = hospital_app.app.state.hospital_store.get_patient("2", "038")
        assert patient["visits"][0]["treatment"] == "Treatment A"
        updated = client.post("/api/patients", json={**record, "first_name": "Ray"})
        assert updated.status_code == 202
        assert hospital_app.app.state.hospital_store.get_patient("2", "038")["details"]["first_name"] == "ray"


def test_individual_json_record_validates_identity_and_fields(hospital_app, monkeypatch):
    monkeypatch.setenv("HOSPITAL_ID", "2")
    monkeypatch.setenv("PPRL_ENFORCE_HOSPITAL_ID", "2")
    with TestClient(hospital_app.app) as client:
        assert client.post("/api/patients", json={"local_patient_id": " ", "hospital_id": "2"}).status_code == 422
        assert client.post("/api/patients", json={"local_patient_id": "x", "hospital_id": "3"}).status_code == 403
        assert client.post("/api/patients", json={"local_patient_id": "x", "clinical_fields": {"patient_id": "other"}}).status_code == 422
        assert client.post("/api/patients", json={"local_patient_id": 123}).status_code == 422
        assert client.post("/api/patients", json={"local_patient_id": "x", "unexpected": "y"}).status_code == 422


def test_review_retry_does_not_duplicate_database_rows(hospital_app, monkeypatch):
    with TestClient(hospital_app.app) as client:
        jid, job = upload(client, conflict=True)
        store = hospital_app.app.state.hospital_store
        base = f"/api/jobs/{jid}/files/001"
        review = client.get(base + "/consolidation-conflicts").json()
        decisions = {"revision": review["revision"], "decisions": [
            {"local_patient_id": "038", "field": "first_name", "value": ""}]}
        assert job["files"][0]["hospital_storage"]["status"] == "awaiting_review"
        assert counts(store)["patient_visits"] == 4
        original = store.confirm
        monkeypatch.setattr(store, "confirm", lambda *a, **kw: (_ for _ in ()).throw(HospitalStorageError("Unavailable")))
        assert client.post(base + "/consolidation-resolutions", json=decisions).status_code == 202
        item = client.get(f"/api/jobs/{jid}").json()["files"][0]
        assert item["status"] == "awaiting_review"
        assert store.get_patient("2", "038")["details"] is None
        monkeypatch.setattr(store, "confirm", original)
        assert client.post(base + "/consolidation-resolutions", json=decisions).status_code == 202
        assert client.get(f"/api/jobs/{jid}").json()["status"] == "success"
        assert client.post(base + "/consolidation-resolutions", json=decisions).status_code == 202
        assert counts(store) == dict(uploads=1, patients=1, patient_visits=4, upload_visits=4, patient_versions=1)
        assert store.get_patient("2", "038")["details"]["first_name"] == ""


def test_prepared_visits_and_decisions_survive_backend_restart(hospital_app):
    with TestClient(hospital_app.app) as client:
        jid, _ = upload(client, conflict=True)
    with TestClient(hospital_app.app) as client:
        store = hospital_app.app.state.hospital_store
        assert len(store.get_patient("2", "038")["visits"]) == 4
        base = f"/api/jobs/{jid}/files/001"
        review = client.get(base + "/consolidation-conflicts").json()
        response = client.post(base + "/consolidation-resolutions", json={
            "revision": review["revision"], "decisions": [
                {"local_patient_id": "038", "field": "first_name", "value": "ram"}]})
        assert response.status_code == 202
    with TestClient(hospital_app.app) as client:
        store = hospital_app.app.state.hospital_store
        assert store.get_patient("2", "038")["details"]["first_name"] == "ram"
        assert counts(store)["patient_versions"] == 1
        assert client.get(f"/api/jobs/{jid}").json()["status"] == "success"


def test_configuration_keeps_existing_credentials(tmp_path):
    import importlib.util
    script = Path(__file__).resolve().parents[2] / "scripts" / "configure_hospital_database.py"
    spec = importlib.util.spec_from_file_location("hospital_setup", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    paths = module.configure(tmp_path)
    contents = [p.read_bytes() for p in paths]
    assert all(b"REPLACE" not in c for c in contents)
    module.configure(tmp_path)
    assert contents == [p.read_bytes() for p in paths]


def test_local_lookup_returns_saved_details_without_broker(hospital_app, monkeypatch):
    with TestClient(hospital_app.app) as client:
        upload(client)
        monkeypatch.setenv("HOSPITAL_ID", "2")
        monkeypatch.setattr(hospital_app.broker_client, "information_request",
                            lambda *a, **kw: pytest.fail("Local lookup must not contact the broker"))
        response = client.post("/api/patients/lookup", json={"patient_id": "038"})
        assert response.status_code == 200
        result = response.json()
        from src.hospital.response_contracts import LocalPatient
        LocalPatient.model_validate(result)
        assert result["hospital_id"] == "2"
        assert result["details"]["first_name"] == "ram"
        assert result["details"]["phone"] == "+61477855754"
        assert result["visits"][0]["note"] == "Clinical note café"
        assert result["details_status"] == "confirmed"
        assert result["visit_total"] == 1
        assert response.headers["cache-control"] == "no-store"
        assert all(key not in str(result) for key in ["source_path", "source_sha256", "DATABASE_URL"])
        assert client.post("/api/patients/lookup", json={"patient_id": "38"}).status_code == 404


def test_local_lookup_cannot_select_another_hospital(hospital_app, monkeypatch, tmp_path):
    with TestClient(hospital_app.app) as client:
        upload(client)
        store = hospital_app.app.state.hospital_store
        path = source(tmp_path, rows(site="1", patient="other", name="Other"), directory="other")
        uid = store.register_upload("b" * 32, "001", path)
        pipeline.process_file(path, tmp_path / "other-output", key=b"x" * 32,
                              hospital_store=store, upload_id=uid)
        monkeypatch.setenv("HOSPITAL_ID", "2")
        assert client.post("/api/patients/lookup", json={"patient_id": "other"}).status_code == 404
        response = client.post("/api/patients/lookup", json={"patient_id": "other", "hospital_id": "1"})
        assert response.status_code == 422
        store.hospital_id = "1"
        assert client.post("/api/patients/lookup", json={"patient_id": "other"}).status_code == 503


def test_local_lookup_requires_hospital_identity_and_database(hospital_app, monkeypatch):
    with TestClient(hospital_app.app) as client:
        response = client.post("/api/patients/lookup", json={"patient_id": "038"})
        assert response.status_code == 503
        assert "HOSPITAL_ID" in response.json()["detail"]
        monkeypatch.setenv("HOSPITAL_ID", "2")
        store = hospital_app.app.state.hospital_store
        hospital_app.app.state.hospital_store = None
        try:
            response = client.post("/api/patients/lookup", json={"patient_id": "038"})
            assert response.status_code == 503
            assert "not configured" in response.json()["detail"]
        finally:
            hospital_app.app.state.hospital_store = store
        monkeypatch.setattr(store, "get_patient", lambda *a, **kw: (_ for _ in ()).throw(HospitalStorageError("private diagnostics")))
        response = client.post("/api/patients/lookup", json={"patient_id": "038"})
        assert response.status_code == 503
        assert "private diagnostics" not in response.text


def test_local_lookup_pages_visits_before_review(hospital_app, monkeypatch):
    with TestClient(hospital_app.app) as client:
        upload(client, conflict=True)
        monkeypatch.setenv("HOSPITAL_ID", "2")
        pages = [client.post("/api/patients/lookup", json={"patient_id": "038", "offset": i, "limit": 2}).json()
                 for i in [0, 2]]
        assert all(p["details"] is None and p["details_status"] == "awaiting_review" for p in pages)
        assert all(p["visit_total"] == 4 and len(p["visits"]) == 2 for p in pages)
        assert len({v["visit_date"] for p in pages for v in p["visits"]}) == 4


@pytest.mark.parametrize("body", [
    {"patient_id": " "}, {"patient_id": 38}, {"patient_id": "x" * 201},
    {"patient_id": "038", "limit": 101}, {"patient_id": "038", "offset": -1},
    {"patient_id": "038", "limit": True},
])
def test_local_lookup_validates_input(hospital_app, body):
    with TestClient(hospital_app.app) as client:
        assert client.post("/api/patients/lookup", json=body).status_code == 422


def test_compose_keeps_broker_off_hospital_database_network():
    yaml = pytest.importorskip("yaml")
    project = Path(__file__).resolve().parents[2]
    compose = yaml.safe_load((project / "compose.yaml").read_text())
    services = compose["services"]
    assert "hospital-private" in services["backend"]["networks"]
    assert "hospital-private" not in services["broker"]["networks"]
    assert "hospital-private" not in services["postgres"]["networks"]
    assert services["frontend"]["networks"] == ["hospital-interface"]
    assert "hospital-interface" in services["backend"]["networks"]
    assert "hospital-interface" not in services["broker-proxy"].get("networks", [])
    assert not services["hospital-postgres"].get("ports")
    assert ".env.hospital-db" not in services["broker"]["env_file"]
    assert "pprl-hospital-db:/var/lib/postgresql/data" in services["hospital-postgres"]["volumes"]


def test_request_preview_is_bound_to_recipient_and_db(hospital_app, monkeypatch):
    with TestClient(hospital_app.app) as client:
        upload(client)
        monkeypatch.setenv('HOSPITAL_ID', '2')
        rid = '11111111-1111-4111-8111-111111111111'
        request = {'id': rid, 'direction': 'incoming', 'status': 'waiting', 'patient_id': '038', 'requester_site': '1'}
        monkeypatch.setattr(hospital_app.broker_client, 'information_request', lambda *a, **k: request)
        result = client.get(f'/api/information-requests/{rid}/preview').json()
        from src.hospital.response_contracts import InformationPreview
        InformationPreview.model_validate(result)
        assert result['details']['first_name'] == 'ram'
        assert result['visits'][0]['fields']['diagnosis_code'] == 'D1'
        assert not {'first_name', 'email', 'phone', 'fake_medicare_id'} & set(result['visits'][0]['fields'])
        request['direction'] = 'outgoing'
        assert client.get(f'/api/information-requests/{rid}/preview').status_code == 404
        request.update(direction='incoming', status='received')
        assert client.get(f'/api/information-requests/{rid}/preview').status_code == 409


def test_selected_response_keeps_frozen_encrypted_retry(hospital_app, monkeypatch):
    with TestClient(hospital_app.app) as client:
        upload(client)
        monkeypatch.setenv('HOSPITAL_ID', '2')
        rid = '11111111-1111-4111-8111-111111111111'
        request = {'id': rid, 'direction': 'incoming', 'status': 'waiting', 'patient_id': '038', 'requester_site': '1'}
        monkeypatch.setattr(hospital_app.broker_client, 'information_request', lambda *a, **k: request)
        preview = client.get(f'/api/information-requests/{rid}/preview').json()
        encrypted = []
        def encrypt(text, *args):
            encrypted.append(text)
            return {'algorithm': 'RSA-OAEP-256+A256GCM', 'encrypted_key': 'x', 'nonce': 'n', 'ciphertext': 'opaque'}
        monkeypatch.setattr(hospital_app.information_crypto, 'encrypt_note', encrypt)
        monkeypatch.setattr(hospital_app, 'retry_information_responses', lambda: None)
        body = {'revision': preview['revision'], 'fields': [], 'visit_ids': [preview['visits'][0]['id']], 'note': ''}
        url = f'/api/information-requests/{rid}/selected-response'
        assert client.post(url, json={**body, 'patient_id': 'someone-else'}).status_code == 422
        assert client.post(url, json={**body, 'revision': 'b'*64}).status_code == 409
        assert client.post(url, json=body).status_code == 200
        assert 'test@example.com' not in encrypted[0] and '1537425047' not in encrypted[0]
        assert 'Clinical note' in encrypted[0]
        assert client.post(url, json=body).status_code == 200
        assert len(encrypted) == 1, 'Retry reuses the exact encrypted envelope'
        assert client.post(url, json={**body, 'note': 'different'}).status_code == 409
        path = hospital_app.information_file('outbox', rid, '2')
        saved = path.read_text()
        assert 'Clinical note' not in saved and 'test@example.com' not in saved
        assert client.post(f'/api/information-requests/{rid}/decline').status_code == 409
