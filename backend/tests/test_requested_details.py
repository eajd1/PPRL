"""Request choices persist and constrain previews, encrypted payloads and receipt."""
import importlib.util
import json
from pathlib import Path
import uuid

from fastapi import HTTPException
import pytest
from sqlalchemy import Column, MetaData, String, Table, create_engine, inspect, text, update

from test_information_workflow import exchange, headers, patient
from test_information_end_to_end import hospitals
from src.broker.models import InformationRequest
from src.hospital import information_crypto, information_delivery, information_response


def scope(fields=None, clinical=None):
    return {'fields': fields or [], 'clinical_fields': clinical or []}


def create_request(client, requested):
    result = client.post('/api/v1/information-requests', headers=headers('1'),
                         json={'patient_id': 'patient-1', 'requested_details': requested})
    assert result.status_code == 201, result.text
    return result.json()['id']


@pytest.mark.parametrize('requested', [None, {}, scope(), scope(['email', 'email']),
    scope(['unknown']), scope(clinical=['unknown']), scope(clinical=['note', 'note']),
    {**scope(clinical=['note']), 'note': 'Patient information must not go in metadata'}])
def test_invalid_request_selections_rejected_at_broker(exchange, requested):
    response = exchange.post('/api/v1/information-requests', headers=headers('1'),
                             json={'patient_id': 'patient-1', 'requested_details': requested})
    assert response.status_code == 422
    assert exchange.get('/api/v1/information-requests', headers=headers('1')).json()['outgoing_total'] == 0


def test_scope_reaches_inbox_details_history_and_database(exchange):
    requested = scope(['first_name'], ['diagnosis', 'treatment'])
    rid = create_request(exchange, requested)
    incoming = exchange.get('/api/v1/information-requests', headers=headers('2')).json()['incoming'][0]
    outgoing = exchange.get('/api/v1/information-requests', headers=headers('1')).json()['outgoing'][0]
    assert incoming['patient_id'] == 'patient-2'
    assert incoming['requested_details'] == outgoing['requested_details'] == requested
    for site in ['1', '2']:
        assert exchange.get('/api/v1/information-requests/' + rid, headers=headers(site)).json()['requested_details'] == requested
    latest = exchange.post('/api/v1/information-requests/links', headers=headers('1'), json={'patient_id': 'patient-1'}).json()
    assert latest['latest_request']['requested_details'] == requested
    with exchange.app.state.sessions() as db:
        assert db.get(InformationRequest, uuid.UUID(rid)).requested_details == requested
    second = create_request(exchange, scope(clinical=['note']))
    assert second != rid, 'Multiple requests for the same patient are intentionally allowed'


def test_legacy_request_scope_is_null_and_stays_readable(exchange):
    rid = create_request(exchange, scope(clinical=['diagnosis']))
    with exchange.app.state.sessions.begin() as db:
        db.execute(update(InformationRequest).where(InformationRequest.id == uuid.UUID(rid)).values(requested_details=None))
    data = exchange.get('/api/v1/information-requests/' + rid, headers=headers('2')).json()
    assert data['requested_details'] is None
    record = patient()
    assert information_response.preview(record)['details']['email'] == 'private@example.test'


def test_preview_and_snapshot_filter_the_actual_visit_fields():
    record = patient()
    record['visits'][0].update(treatment='Unrequested treatment', note='Unrequested note', extra_test='Unrequested test')
    requested = scope(['first_name'], ['diagnosis'])
    preview = information_response.preview(record, requested)
    assert preview['details'] == {'first_name': 'Private name'}
    assert preview['visits'][0]['fields'] == {'diagnosis_code': 'D1'}
    encoded = information_response.build_response(record, [], ['visit-a'], 'a'*64, '', 'request', '2', '1', 'now', requested)
    payload = information_response.decode_response(encoded, 'request', '2', '1')['payload']
    assert payload['details'] == {} and payload['visits'] == [{'diagnosis_code': 'D1'}]
    assert payload['requested_details'] == requested
    assert 'Unrequested' not in encoded and 'Private name' not in encoded and 'private@example' not in encoded
    for fields, visits, note in [(['email'], [], ''), ([], ['visit-a'], 'Unrequested note')]:
        with pytest.raises(HTTPException) as error:
            information_response.build_response(record, fields, visits, 'a'*64, note, 'request', '2', '1', 'now', requested)
        assert error.value.status_code == 422
    with pytest.raises(HTTPException):
        information_response.build_response(record, [], ['visit-a'], 'a'*64, '', 'request', '2', '1', 'now', scope(['first_name']))


def test_unknown_visit_columns_require_explicit_other_fields_selection():
    record = patient()
    record['visits'][0].update(extra_test='A result', note='Not requested')
    requested = scope(clinical=['other_visit_fields'])
    preview = information_response.preview(record, requested)
    assert preview['details'] == {}
    assert preview['visits'][0]['fields'] == {'extra_test': 'A result'}
    # A request for a field absent from a visit must not silently send everything else.
    with pytest.raises(HTTPException, match='populated requested'):
        information_response.build_response(record, [], ['visit-a'], 'a'*64, '', 'request', '2', '1', 'now', scope(clinical=['treatment']))


def test_receiver_uses_original_request_instead_of_sender_claims():
    content = {'payload': {'details': {}, 'visits': [{'diagnosis_code': 'D1', 'note': 'Unrequested note'}], 'note': ''}}
    with pytest.raises(ValueError, match='outside'):
        information_response.check_received_scope(content, scope(clinical=['diagnosis']))
    with pytest.raises(ValueError, match='match'):
        information_response.check_received_scope({'payload': {'details': {}, 'visits': [], 'note': '',
            'requested_details': scope(clinical=['note'])}}, scope(clinical=['diagnosis']))
    with pytest.raises(ValueError):
        information_response.check_received_scope({'note': 'Legacy free text'}, scope(clinical=['diagnosis']))
    approved = information_response.check_received_scope({'note': 'Approved free text'}, scope(clinical=['note']))
    assert approved['payload']['note'] == 'Approved free text'


def test_scoped_request_preview_encrypted_delivery_and_saved_history(hospitals):
    call, cycle, stores, roots, tls = hospitals
    requested = scope(clinical=['diagnosis'])
    invalid = call('1', 'POST', '/api/information-requests', {'patient_id': 'patient-1'})
    assert invalid.status_code == 422
    created = call('1', 'POST', '/api/information-requests', {'patient_id': 'patient-1', 'requested_details': requested})
    assert created.status_code == 201
    rid = created.json()['id']; base = '/api/information-requests/' + rid
    preview = call('2', 'GET', base + '/preview').json()
    assert preview['requested_details'] == requested
    assert preview['details'] == {} and preview['visits'][0]['fields'] == {'diagnosis_code': 'D1'}
    body = {'revision': preview['revision'], 'fields': [], 'visit_ids': [preview['visits'][0]['id']], 'note': ''}
    assert call('2', 'POST', base + '/selected-response', {**body, 'fields': ['email']}).status_code == 422
    assert call('2', 'POST', base + '/selected-response', {**body, 'note': 'Not requested'}).status_code == 422
    assert call('2', 'POST', base + '/response', {'note': 'Not requested'}).status_code == 422
    assert call('2', 'POST', base + '/selected-response', body).status_code == 200
    outbox = next((roots['2'] / 'information/outbox').glob('*.json')).read_text()
    assert 'diagnosis_code' not in outbox and 'Approved clinical snapshot' not in outbox
    cycle('1')
    history = call('1', 'GET', '/api/information-responses').json()
    detail = call('1', 'GET', '/api/information-responses/' + history['items'][0]['id']).json()
    assert detail['payload']['requested_details'] == requested
    assert detail['payload']['visits'] == [{'diagnosis_code': 'D1'}]
    assert 'Approved clinical snapshot' not in json.dumps(detail)
    assert call('1', 'GET', base).json()['recipients'][0]['status'] == 'received'


def test_unrequested_encrypted_content_is_not_saved_or_acknowledged(hospitals):
    call, cycle, stores, roots, tls = hospitals
    requested = scope(clinical=['diagnosis'])
    created = call('1', 'POST', '/api/information-requests', {'patient_id': 'patient-1', 'requested_details': requested})
    rid = created.json()['id']
    # An older sender may not embed a scope. The original broker request still applies.
    envelope = information_crypto.encrypt_note('Unrequested old-sender note', rid, '2', '1')
    from app import main
    main.broker_client.information_request('2', 'POST', '/' + rid + '/response', envelope)
    cycle('1')
    assert stores['1'].information_history('1', 'received')['total'] == 0
    assert information_delivery.read_errors(roots['1'])[0]['phase'] == 'decrypt'
    assert len(main.broker_client.information_request('1', 'GET', '')['deliveries']) == 1


@pytest.mark.parametrize('note_only', [False, True])
def test_personal_only_and_note_only_requests_deliver(hospitals, note_only):
    call, cycle, stores, roots, tls = hospitals
    requested = scope(clinical=['note']) if note_only else scope(['first_name'])
    created = call('1', 'POST', '/api/information-requests', {'patient_id': 'patient-1', 'requested_details': requested})
    rid = created.json()['id']; base = '/api/information-requests/' + rid
    preview = call('2', 'GET', base + '/preview').json()
    if note_only:
        assert preview['details'] == {}
        sent = call('2', 'POST', base + '/response', {'note': 'Approved note only'})
    else:
        assert set(preview['details']) == {'first_name'}
        sent = call('2', 'POST', base + '/selected-response', {'revision': preview['revision'],
                    'fields': ['first_name'], 'visit_ids': [], 'note': ''})
    assert sent.status_code == 200, sent.text
    cycle('1')
    history = call('1', 'GET', '/api/information-responses').json()
    payload = call('1', 'GET', '/api/information-responses/' + history['items'][0]['id']).json()['payload']
    assert payload['requested_details'] == requested and payload['visits'] == []
    assert payload['details'] == ({} if note_only else preview['details'])
    assert payload['note'] == ('Approved note only' if note_only else '')


def test_migration_retains_old_requests_and_is_the_only_head(monkeypatch):
    from alembic.config import Config
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from alembic.script import ScriptDirectory
    backend = Path(__file__).resolve().parents[1]
    config = Config(str(backend / 'alembic.ini'))
    config.set_main_option('script_location', str(backend / 'migrations'))
    assert ScriptDirectory.from_config(config).get_heads() == ['0005_information_scope']
    path = backend / 'migrations/versions/0005_information_scope.py'
    spec = importlib.util.spec_from_file_location('scope_migration', path)
    migration = importlib.util.module_from_spec(spec); spec.loader.exec_module(migration)
    engine = create_engine('sqlite://')
    with engine.begin() as connection:
        old = Table('information_requests', MetaData(), Column('id', String, primary_key=True), Column('requester_patient_id', String))
        old.create(connection)
        connection.execute(old.insert().values(id='old-request', requester_patient_id='038'))
        monkeypatch.setattr(migration, 'op', Operations(MigrationContext.configure(connection)))
        migration.upgrade()
        assert connection.execute(text('SELECT requester_patient_id, requested_details FROM information_requests')).one() == ('038', None)
        assert 'requested_details' in {column['name'] for column in inspect(connection).get_columns('information_requests')}
    engine.dispose()
