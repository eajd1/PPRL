"""Real encryption and hospital databases through both APIs; broker uses a SQLite test adapter."""
import csv
import io
from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from test_information_workflow import exchange, headers
from app import main
from src.hospital import pipeline
from src.hospital.database import HospitalStore


class OneCycle:
    stopped = False
    def is_set(self):
        return self.stopped
    def wait(self, seconds):
        self.stopped = True


@pytest.fixture
def hospitals(exchange, tmp_path, monkeypatch):
    monkeypatch.setattr(pipeline.tokens, 'TOKEN_KEY_ID', 'test-key')
    roots = {s: tmp_path / ('hospital-' + s) for s in ['1', '2']}
    stores = {}
    tls = tmp_path / 'tls'
    for site in ['1', '2']:
        root = roots[site]; root.mkdir()
        store = HospitalStore('sqlite:///' + str(root / 'hospital.db'), hospital_id=site)
        stores[site] = store
        row = dict(hospital_id=site, local_patient_id='patient-' + site, first_name='Private',
                   last_name='Name', date_of_birth='2011-03-09', email='private@example.test',
                   phone='0477855754', sex='U', postcode='2363', fake_medicare_id='1537425047',
                   private_healthcare='8101332077', diagnosis_code='D1', note='Approved clinical snapshot')
        output = io.StringIO(); writer = csv.DictWriter(output, fieldnames=list(row)); writer.writeheader(); writer.writerow(row)
        path = root / f'hospital{site}.csv'; path.write_text(output.getvalue())
        uid = store.register_upload(site * 32, '001', path)
        pipeline.process_file(path, root / 'output', key=b'x'*32, hospital_store=store, upload_id=uid)
        bundle = tls / ('hospital' + site); bundle.mkdir(parents=True, exist_ok=True)
        key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
        (bundle / 'encryption.key').write_bytes(key.private_bytes(serialization.Encoding.PEM,
             serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
        for sender in ['1', '2']:
            peers = tls / ('hospital' + sender) / 'peers'; peers.mkdir(parents=True, exist_ok=True)
            (peers / ('hospital' + site + '.pub')).write_bytes(key.public_key().public_bytes(
                serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo))
    monkeypatch.setenv('PPRL_TLS_DIR', str(tls))

    def bridge(site, method, suffix, body=None):
        response = exchange.request(method, '/api/v1/information-requests' + suffix,
                                    headers=headers(site), json=body)
        if response.is_error:
            raise HTTPException(response.status_code, response.json().get('detail', 'Broker error'))
        return response.json()
    monkeypatch.setattr(main.broker_client, 'information_request', bridge)

    def select(site):
        monkeypatch.setenv('HOSPITAL_ID', site)
        monkeypatch.setattr(main, 'RUNTIME', roots[site])
        main.app.state.hospital_store = stores[site]

    def call(site, method, path, body=None):
        select(site)
        client = TestClient(main.app)
        try:
            return client.request(method, path, json=body)
        finally:
            client.close()

    def cycle(site):
        select(site)
        main.information_retry_loop(OneCycle())

    yield call, cycle, stores, roots, tls
    for store in stores.values(): store.close()
    main.app.state.hospital_store = None


def approve(call):
    response = call('1', 'POST', '/api/information-requests', {'patient_id': 'patient-1',
        'requested_details': {'fields': [], 'clinical_fields': ['diagnosis', 'note']}})
    assert response.status_code == 201, response.text
    rid = response.json()['id']
    info = call('2', 'GET', f'/api/information-requests/{rid}/preview')
    assert info.status_code == 200, info.text
    data = info.json()
    result = call('2', 'POST', f'/api/information-requests/{rid}/selected-response',
                  {'revision': data['revision'], 'fields': [], 'visit_ids': [data['visits'][0]['id']], 'note': ''})
    assert result.status_code == 200, result.text
    return rid


def test_delivery_without_browser_and_persistent_history(hospitals, monkeypatch):
    call, cycle, stores, roots, tls = hospitals
    rid = approve(call)
    assert call('2', 'GET', '/api/information-responses?direction=sent').json()['items'][0]['status'] == 'awaiting_receipt'
    cycle('1')  # Requester backend receives and acknowledges without a browser poll.
    received = call('1', 'GET', '/api/information-responses').json()
    assert received['total'] == 1
    detail = call('1', 'GET', '/api/information-responses/' + received['items'][0]['id']).json()
    assert detail['payload']['details'] == {}
    assert detail['payload']['visits'][0]['note'] == 'Approved clinical snapshot'
    assert 'private@example' not in str(detail['payload'])
    assert call('2', 'GET', '/api/information-responses/' + received['items'][0]['id']).status_code == 404
    request = call('1', 'GET', '/api/information-requests/' + rid).json()
    assert request['recipients'][0]['status'] == 'received'
    assert request['recipients'][0]['response']['visits'][0]['diagnosis_code'] == 'D1'
    cycle('2')
    assert not list((roots['2'] / 'information' / 'outbox').glob('*.json'))
    assert call('2', 'GET', '/api/information-responses?direction=sent').json()['items'][0]['status'] == 'received'
    history = call('2', 'GET', '/api/information-requests?incoming_history=true').json()
    assert history['incoming_total'] == 1 and history['incoming'][0]['sent_history_id']
    stores['1'].close()
    stores['1'] = HospitalStore('sqlite:///' + str(roots['1'] / 'hospital.db'), hospital_id='1')
    assert call('1', 'GET', '/api/information-responses').json()['total'] == 1
    cycle('1')
    assert call('1', 'GET', '/api/information-responses').json()['total'] == 1, 'Retries do not duplicate history'
    def offline(*args, **kwargs):
        raise HTTPException(503, 'Broker unavailable')
    monkeypatch.setattr(main.broker_client, 'information_request', offline)
    assert call('1', 'GET', '/api/information-responses').json()['total'] == 1, 'Saved responses work offline'
    assert call('1', 'GET', '/api/information-responses/' + received['items'][0]['id']).status_code == 200



def test_bad_key_is_visible_and_never_acknowledged_then_recovers(hospitals):
    call, cycle, stores, roots, tls = hospitals
    rid = approve(call)
    private = tls / 'hospital1' / 'encryption.key'; backup = private.with_suffix('.backup'); private.rename(backup)
    cycle('1')
    assert call('1', 'GET', '/api/information-responses').json()['total'] == 0
    pending = call('1', 'GET', '/api/information-requests').json()
    assert pending['delivery_errors'][0]['phase'] == 'decrypt'
    assert pending['outgoing'][0]['recipients'][0]['status'] == 'waiting'
    assert list((roots['2'] / 'information' / 'outbox').glob('*.json')), 'Sender keeps durable encrypted retry'
    backup.rename(private)
    cycle('1'); cycle('2')
    received = call('1', 'GET', '/api/information-responses').json()
    assert received['total'] == 1 and received['delivery_errors'] == []
