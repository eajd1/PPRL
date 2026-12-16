"""Durable local receipt, history and acknowledgement of encrypted responses."""
import json
import os
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path

from fastapi import HTTPException
from . import information_crypto, information_response
from .broker_client import delivery_lock
from .database import HospitalStorageError


def receive(data, site, runtime, store, broker_request, save):
    errors = []
    for delivery in data.pop('deliveries', []):
        try:
            rid, sender = str(uuid.UUID(str(delivery['request_id']))), str(delivery['site_id'])
            if not re.fullmatch(r'[0-9]+', sender):
                continue
        except (ValueError, KeyError, TypeError):
            continue
        target = Path(runtime) / 'information' / 'received' / f'{rid}_{sender}.json'
        error_path = Path(runtime) / 'information' / 'delivery-errors' / f'{rid}_{sender}.json'
        phase = 'decrypt'
        try:
            with delivery_lock(target):
                secured = os.environ.get("PPRL_E2EE_MODE", "legacy") == "secured"
                if secured:
                    from ..envelope_schema import SignedEnvelope
                    from . import secure_information
                    envelope = {key: delivery[key] for key in SignedEnvelope.model_fields}
                    plain, patient_id, digest, message_id, signing_pem = secure_information.decrypt_response(envelope, rid, sender, site, store)
                    if str(delivery['patient_id']) != patient_id:
                        raise ValueError("Response patient identity mismatch")
                else:
                    envelope = {key: delivery[key] for key in ('algorithm', 'encrypted_key', 'nonce', 'ciphertext')}
                    plain = information_crypto.decrypt_note(envelope, rid, sender, site)
                    patient_id = delivery['patient_id']
                content = information_response.decode_response(plain, rid, sender, site)
                saved = {'request_id': rid, 'site_id': sender, 'patient_id': patient_id, **content}
                phase = 'save'
                if target.exists() and json.loads(target.read_text(encoding='utf-8')) != saved:
                    raise ValueError('Conflicting saved response')
                if secured:
                    store.save_verified_response(site=site, sender=sender, request_id=rid, patient_id=patient_id,
                        message_id=message_id, envelope_digest=digest, envelope=envelope,
                        signing_certificate_pem=signing_pem,
                        payload=content.get('payload', {'note': content.get('note', '')}))
                elif store:
                    store.save_information_response(site, 'received', rid, sender, delivery['patient_id'],
                        content.get('payload', {'note': content.get('note', '')}), 'received')
                if not target.exists():
                    save(target, saved)
                phase = 'ack'
                broker_request(site, 'POST', f'/{rid}/ack/{sender}')
                error_path.unlink(missing_ok=True)
        except (HTTPException, OSError, ValueError, KeyError, HospitalStorageError):
            message = {'decrypt': 'Response could not be decrypted or validated. Check the hospital encryption-key bundles.',
                       'save': 'Response could not be saved locally. Check the hospital database and storage.',
                       'ack': 'Response saved locally; delivery acknowledgement is pending.'}[phase]
            error = {'request_id': rid, 'site_id': sender, 'message': message, 'phase': phase,
                     'updated_at': datetime.now(timezone.utc).isoformat()}
            errors.append(error)
            try:
                save(error_path, error)
            except OSError:
                pass
    data['delivery_errors'] = read_errors(runtime)
    return data


def import_received(runtime, site, store):
    """Retain previously received responses in the new database history."""
    if not store:
        return
    for path in (Path(runtime) / 'information' / 'received').glob('*.json'):
        try:
            saved = json.loads(path.read_text(encoding='utf-8'))
            rid, peer = str(uuid.UUID(saved['request_id'])), str(saved['site_id'])
            if not re.fullmatch(r'[0-9]+', peer):
                continue
            store.save_information_response(site, 'received', rid, peer, saved['patient_id'],
                saved.get('payload', {'note': saved.get('note', '')}), 'received',
                recorded_at=datetime.fromtimestamp(path.stat().st_mtime, timezone.utc))
        except (OSError, ValueError, KeyError, HospitalStorageError):
            continue


def read_errors(runtime):
    result = []
    paths = []
    for path in (Path(runtime) / 'information' / 'delivery-errors').glob('*.json'):
        try:
            paths.append((path.stat().st_mtime, path))
        except OSError:
            continue
    for _, path in sorted(paths, reverse=True)[:20]:
        try:
            result.append(json.loads(path.read_text(encoding='utf-8')))
        except (OSError, ValueError):
            continue
    return result
