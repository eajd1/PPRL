"""Exercise request routing and decisions with a SQLite API test adapter."""
import json
import uuid
from datetime import datetime, timezone

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from src.broker import api
from src.broker.config import Settings, credential_hash
from src.broker.models import (Hospital, GlobalPatient, HospitalRecord, Membership,
                                InformationRequest, InformationRecipient)
from src.hospital.information_response import build_response, preview, decode_response


@pytest.fixture
def exchange(monkeypatch):
    engine = create_engine('sqlite://', connect_args={'check_same_thread': False}, poolclass=StaticPool)
    tables = [m.__table__ for m in [Hospital, GlobalPatient, HospitalRecord, Membership, InformationRequest, InformationRecipient]]
    Hospital.metadata.create_all(engine, tables=tables)
    sessions = sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(api, 'connect', lambda settings: (engine, sessions))
    settings = Settings(database_url='postgresql+psycopg://test/test', admin_hash=credential_hash('admin'),
                        hospitals={s: credential_hash('hospital-' + s) for s in ['1', '2', '3']},
                        certificate_registry=False, allow_insecure_test_mode=True)
    with TestClient(api.create_app(settings, start_worker=False)) as client:
        with sessions.begin() as db:
            now = datetime.now(timezone.utc)
            patient = GlobalPatient(first_received_at=now, latest_received_at=now)
            db.add(patient); db.flush()
            for site in ['1', '2', '3']:
                record = HospitalRecord(site_id=site, local_patient_id='patient-' + site,
                    status='linked', first_received_at=now, latest_received_at=now, content_changed_at=now)
                db.add(record); db.flush()
                db.add(Membership(record_id=record.id, patient_id=patient.id, site_id=site))
        yield client
    engine.dispose()


def headers(site):
    return {'Authorization': 'Bearer hospital-' + site}


def create(client):
    response = client.post('/api/v1/information-requests', headers=headers('1'), json={'patient_id': 'patient-1'})
    assert response.status_code == 201, response.text
    return response.json()['id']


def test_multiple_requests_and_server_paging(exchange):
    ids = [create(exchange) for _ in range(12)]
    assert len(set(ids)) == 12
    first = exchange.get('/api/v1/information-requests?limit=10', headers=headers('2')).json()
    second = exchange.get('/api/v1/information-requests?limit=10&incoming_offset=10', headers=headers('2')).json()
    assert first['incoming_total'] == second['incoming_total'] == 12
    assert len(first['incoming']) == 10 and len(second['incoming']) == 2
    assert {r['id'] for r in first['incoming']}.isdisjoint(r['id'] for r in second['incoming'])
    assert all(r['patient_id'] == 'patient-2' for r in first['incoming'])


def test_decline_is_scoped_persistent_and_not_received(exchange):
    rid = create(exchange); base = '/api/v1/information-requests/' + rid
    assert exchange.post(base + '/decline', headers=headers('1')).status_code == 404
    assert exchange.post(base + '/decline', headers=headers('2')).json()['status'] == 'declined'
    assert exchange.post(base + '/decline', headers=headers('2')).status_code == 200
    detail = exchange.get(base, headers=headers('1')).json()
    assert detail['recipients'] == [{'site_id': '2', 'status': 'declined'}, {'site_id': '3', 'status': 'waiting'}]
    assert exchange.get('/api/v1/information-requests', headers=headers('2')).json()['incoming_total'] == 0
    assert exchange.get(base, headers=headers('2')).json()['status'] == 'declined'
    envelope = {'algorithm': 'RSA-OAEP-256+A256GCM', 'encrypted_key': 'a', 'nonce': 'b', 'ciphertext': 'c'}
    assert exchange.post(base + '/response', headers=headers('2'), json=envelope).status_code == 409
    assert exchange.post(base + '/ack/2', headers=headers('1')).status_code == 409


def test_encrypted_delivery_and_ack_are_scoped(exchange):
    rid = create(exchange); base = '/api/v1/information-requests/' + rid
    envelope = {'algorithm': 'RSA-OAEP-256+A256GCM', 'encrypted_key': 'a', 'nonce': 'b', 'ciphertext': 'c'}
    assert exchange.post(base + '/response', headers=headers('1'), json=envelope).status_code == 404
    assert exchange.post(base + '/response', headers=headers('2'), json=envelope).status_code == 200
    assert exchange.post(base + '/decline', headers=headers('2')).status_code == 409
    assert exchange.get(base, headers=headers('2')).json()['status'] == 'sending'
    assert exchange.get('/api/v1/information-requests', headers=headers('3')).json()['deliveries'] == []
    listing = exchange.get('/api/v1/information-requests', headers=headers('1')).json()
    from src.broker.response_contracts import InformationListing
    InformationListing.model_validate(listing)
    delivered = listing['deliveries']
    assert len(delivered) == 1 and delivered[0]['ciphertext'] == 'c'
    assert exchange.post(base + '/ack/2', headers=headers('3')).status_code == 404
    assert exchange.post(base + '/ack/2', headers=headers('1')).status_code == 200
    assert exchange.post(base + '/ack/2', headers=headers('1')).status_code == 200
    assert exchange.get('/api/v1/information-requests', headers=headers('1')).json()['deliveries'] == []


def patient():
    return {'hospital_id': '2', 'local_patient_id': '8', 'revision': 'a'*64, 'details_status': 'confirmed',
            'details': {'first_name': 'Private name', 'email': 'private@example.test'}, 'visit_ids': ['visit-a'],
            'visits': [{'first_name': 'Private name', 'email': 'private@example.test', 'hospital_id': '2',
                        'local_patient_id': '8', 'diagnosis_code': 'D1', 'visit_date': '2026-01-01'}],
            'visit_total': 1, 'offset': 0}


def test_response_uses_only_selected_db_fields_and_snapshot():
    record = patient()
    assert preview(record)['visits'][0]['fields'] == {'diagnosis_code': 'D1', 'visit_date': '2026-01-01'}
    encoded = build_response(record, [], ['visit-a'], 'a'*64, '', 'request', '2', '1', 'now')
    assert 'Private name' not in encoded and 'private@example' not in encoded
    assert 'local_patient_id' not in encoded
    result = decode_response(encoded, 'request', '2', '1')['payload']
    assert result['details'] == {} and result['visits'][0]['diagnosis_code'] == 'D1'
    assert decode_response('legacy note', 'request', '2', '1') == {'note': 'legacy note'}
    with pytest.raises(ValueError): decode_response(encoded, 'another-request', '2', '1')
    for fields, visits, revision in [(['diagnosis_code'], [], 'a'*64), ([], ['another-patient-visit'], 'a'*64),
                                     ([], ['visit-a'], 'b'*64), ([], [], 'a'*64)]:
        with pytest.raises(HTTPException): build_response(record, fields, visits, revision, '', 'request', '2', '1', 'now')


def test_patient_link_lookup_is_read_only_and_scoped(exchange):
    from sqlalchemy import func, select
    url = '/api/v1/information-requests/links'
    for _ in range(2):
        result = exchange.post(url, headers=headers('1'), json={'patient_id': 'patient-1'}).json()
        assert result['status'] == 'linked' and result['linked_hospitals'] == ['2', '3']
        assert result['latest_request'] is None
    with exchange.app.state.sessions() as db:
        assert db.scalar(select(func.count()).select_from(InformationRequest)) == 0
    assert exchange.post(url, headers=headers('1'), json={'patient_id': 'patient-2'}).json()['status'] == 'not_submitted'
    rid = create(exchange)
    exchange.post('/api/v1/information-requests/' + rid + '/decline', headers=headers('2'))
    result = exchange.post(url, headers=headers('1'), json={'patient_id': 'patient-1'}).json()
    assert result['latest_request']['id'] == rid
    assert result['latest_request']['recipients'] == [{'site_id': '2', 'status': 'declined'}, {'site_id': '3', 'status': 'waiting'}]
    assert 'patient-2' not in str(result), 'Other hospitals local patient IDs stay private'


def test_link_lookup_distinguishes_unlinked_and_single_hospital(exchange):
    from sqlalchemy import delete
    url = '/api/v1/information-requests/links'
    with exchange.app.state.sessions.begin() as db:
        db.execute(delete(Membership).where(Membership.site_id.in_(['2', '3'])))
    assert exchange.post(url, headers=headers('1'), json={'patient_id': 'patient-1'}).json()['status'] == 'no_linked_hospitals'
    assert exchange.post(url, headers=headers('2'), json={'patient_id': 'patient-2'}).json()['status'] == 'awaiting_linkage'
