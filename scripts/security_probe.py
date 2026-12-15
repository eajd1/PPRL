"""Small read-only security checks for an owned PPRL synthetic-data deployment.

Save as scripts/security_probe.py and run from the project root.
No requests are created, answered or acknowledged; no raw patient values or secrets
are written to the terminal/report. This is a smoke test, not a full pentest.
"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import ssl
import sys
from urllib.parse import urlsplit
import uuid

import httpx
from dotenv import dotenv_values
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID


class Results:
    def __init__(self):
        self.items = []

    def add(self, name, status, detail):
        self.items.append({'test': name, 'status': status, 'detail': detail})
        print(f'{status:7} {name}: {detail}')

    def check(self, name, action, expected, finding=False, missing_is_skip=False):
        try:
            response = action()
        except (httpx.HTTPError, OSError, ssl.SSLError):
            self.add(name, 'ERROR', 'Connection or TLS failed; this does not prove the request was blocked securely.')
            return None
        code = response.status_code
        if code == 404 and missing_is_skip:
            self.add(name, 'SKIP', 'Sample patient was not found; use an existing synthetic ID.')
        elif code in expected:
            self.add(name, 'FINDING' if finding else 'PASS', f'HTTP {code}')
        elif code >= 500:
            self.add(name, 'ERROR', f'HTTP {code}; inspect server logs before interpreting the test.')
        elif code in {401, 403} and finding:
            self.add(name, 'PASS', f'HTTP {code}; unauthenticated access rejected.')
        else:
            self.add(name, 'FAIL', f'Unexpected HTTP {code}; expected {sorted(expected)}.')
        return response


def request(origin, path, *, context=None, token=None, method='GET', body=None, headers=None, timeout=5):
    supplied = dict(headers or {})
    if token:
        supplied['Authorization'] = 'Bearer ' + token
    with httpx.Client(verify=context if context is not None else True, trust_env=False,
                      timeout=timeout, follow_redirects=False) as client:
        return client.request(method, origin.rstrip('/') + path, headers=supplied, json=body)


def bearer(root, site):
    shared = dotenv_values(root / '.env')
    local = dotenv_values(root / ('.env.local-hospital' + site))
    raw = local.get('PPRL_BROKER_CREDENTIALS', shared.get('PPRL_BROKER_CREDENTIALS', '{}'))
    try:
        value = json.loads(raw).get(site)
    except (ValueError, TypeError, AttributeError):
        raise ValueError('Invalid service credential configuration for Hospital ' + site) from None
    if not isinstance(value, str) or not value:
        raise ValueError('Missing service credential for Hospital ' + site)
    return value


def tls_context(bundles, site=None, ca=None):
    context = ssl.create_default_context(cafile=str(bundles / 'broker' / 'ca.crt')) if ca is None else ssl.create_default_context(cadata=ca)
    context.minimum_version = ssl.TLSVersion.TLSv1_3
    if site:
        bundle = bundles / ('hospital' + site)
        context.load_cert_chain(str(bundle / 'client.crt'), str(bundle / 'client.key'))
    return context


def unrelated_ca():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'PPRL unrelated test CA')])
    now = datetime.now(timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(minutes=1))
            .not_valid_after(now + timedelta(days=1)).add_extension(x509.BasicConstraints(ca=True, path_length=None), True)
            .sign(key, hashes.SHA256()))
    return cert.public_bytes(serialization.Encoding.PEM).decode('ascii')


def verification_failure(error):
    current, seen = error, set()
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, ssl.SSLCertVerificationError) or 'CERTIFICATE_VERIFY_FAILED' in str(current):
            return True
        current = current.__cause__ or current.__context__
    return False


def broker_checks(args, results):
    root, bundles = args.project_root, args.cert_dir
    contexts, tokens, ready = {}, {}, []
    for site in ['1', '2', '3']:
        try:
            contexts[site], tokens[site] = tls_context(bundles, site), bearer(root, site)
        except (OSError, ValueError, ssl.SSLError):
            results.add('Hospital ' + site + ' TLS setup', 'ERROR', 'Check its local service credential and certificate files; secrets are not printed.')
            continue
        response = results.check('Hospital ' + site + ' valid identity', lambda s=site: request(args.broker,
            '/api/v1/information-requests?limit=1', context=contexts[s], token=tokens[s], timeout=args.timeout), {200})
        if response is not None and response.status_code == 200:
            ready.append(site)
    if not ready:
        results.add('Broker negative tests', 'SKIP', 'No successful authenticated baseline; fix startup/TLS configuration first.')
        return
    site = ready[0]
    url = '/api/v1/information-requests?limit=1'
    results.check('Missing service credential', lambda: request(args.broker, url, context=contexts[site], timeout=args.timeout), {401, 403})
    results.check('Invalid service credential', lambda: request(args.broker, url, context=contexts[site], token='invalid-security-probe', timeout=args.timeout), {401, 403})
    if len(ready) >= 2:
        other = ready[1]
        results.check('Certificate/credential hospital mismatch', lambda: request(args.broker, url,
            context=contexts[site], token=tokens[other], timeout=args.timeout), {403})
    else:
        results.add('Certificate/credential hospital mismatch', 'SKIP', 'Two working hospital credentials are needed.')
    # Forged headers must not substitute for the client certificate.
    try:
        response = request(args.broker, url, context=tls_context(bundles), token=tokens[site], timeout=args.timeout,
                           headers={'X-Client-Verify': 'SUCCESS', 'X-Proxy-Role': 'hospital'})
        status = 'PASS' if response.status_code in {400, 401, 403, 496} else ('ERROR' if response.status_code >= 500 else 'FAIL')
        results.add('Missing client certificate with forged headers', status, f'HTTP {response.status_code}')
    except (httpx.HTTPError, ssl.SSLError, OSError) as error:
        message = str(error).lower()
        expected = 'certificate required' in message or 'certificate_required' in message
        results.add('Missing client certificate with forged headers', 'PASS' if expected else 'ERROR',
                    'TLS required a client certificate.' if expected else 'Unclassified transport failure; check proxy logs.')
    try:
        request(args.broker, url, context=tls_context(bundles, site, unrelated_ca()), token=tokens[site], timeout=args.timeout)
    except (httpx.HTTPError, ssl.SSLError, OSError) as error:
        results.add('Unrelated server CA', 'PASS' if verification_failure(error) else 'ERROR',
                    'Certificate verification rejected the server.' if verification_failure(error) else 'Unclassified transport failure.')
    else:
        results.add('Unrelated server CA', 'FAIL', 'Server certificate was unexpectedly trusted.')
    try:
        admin = dotenv_values(root / '.env.admin').get('BROKER_ADMIN_TOKEN')
        operator_context = tls_context(bundles)
        if not admin:
            raise ValueError('Missing admin configuration')
    except (OSError, ssl.SSLError, ValueError):
        results.add('Administrator checks', 'SKIP', 'Administrator configuration or broker CA is missing.')
        return
    overview = '/api/v1/admin/overview'
    baseline = results.check('Valid administrator', lambda: request(args.dashboard, overview,
        context=operator_context, token=admin, timeout=args.timeout), {200})
    if baseline is not None and baseline.status_code == 200:
        results.check('Missing administrator credential', lambda: request(args.dashboard, overview,
            context=operator_context, timeout=args.timeout), {401, 403})
        results.check('Hospital credential used as administrator', lambda: request(args.dashboard, overview,
            context=operator_context, token=tokens[site], timeout=args.timeout), {401, 403})
        results.check('Forged operator role on hospital endpoint', lambda: request(args.broker, overview,
            context=contexts[site], token=admin, headers={'X-Proxy-Role': 'operator'}, timeout=args.timeout), {403, 404})
    results.check('Hospital API through operator port', lambda: request(args.dashboard,
        '/api/v1/information-requests?limit=1', context=operator_context, token=tokens[site], timeout=args.timeout), {403, 404})


def portal_checks(args, results):
    history_ids = {}
    for site in ['1', '2', '3']:
        origin = getattr(args, 'hospital' + site)
        health = results.check('Hospital ' + site + ' health', lambda o=origin: request(o, '/api/health', timeout=args.timeout), {200})
        if health is None or health.status_code != 200:
            continue
        if urlsplit(origin).scheme == 'http':
            results.add('Hospital ' + site + ' browser transport', 'FINDING', 'HTTP workspace; use HTTPS before real patient deployment. Localhost binding limits network exposure.')
        results.check('Hospital ' + site + ' environment file exposure', lambda o=origin: request(o, '/.env', timeout=args.timeout), {403, 404})
        results.check('Hospital ' + site + ' forged hospital identity', lambda o=origin: request(o, '/api/patients/lookup',
            method='POST', body={'patient_id': 'security-probe', 'hospital_id': '999'}, timeout=args.timeout), {422})
        results.check('Hospital ' + site + ' oversized page', lambda o=origin: request(o, '/api/patients/lookup',
            method='POST', body={'patient_id': 'security-probe', 'limit': 101}, timeout=args.timeout), {422})
        marker = 'probe-' + uuid.uuid4().hex + "' OR 1=1--"
        results.check('Hospital ' + site + ' SQL-like identifier', lambda o=origin, p=marker: request(o, '/api/patients/lookup',
            method='POST', body={'patient_id': p}, timeout=args.timeout), {404})
        history = results.check('Hospital ' + site + ' history without staff login', lambda o=origin: request(o,
            '/api/information-responses?limit=1', timeout=args.timeout), {200}, finding=True)
        if history is not None and history.status_code == 200:
            try:
                data = history.json()
                if data.get('items'):
                    history_ids[site] = data['items'][0]['id']
            except (ValueError, KeyError, TypeError):
                results.add('Hospital ' + site + ' history response', 'ERROR', 'Invalid response schema.')
            cache = history.headers.get('cache-control', '').lower()
            results.add('Hospital ' + site + ' response cache policy', 'PASS' if 'no-store' in cache else 'FINDING',
                        'No-store present.' if 'no-store' in cache else 'Sensitive responses need Cache-Control: no-store.')
        if args.sample_patient_id and site == args.sample_site:
            results.check('Known synthetic patient lookup without staff login', lambda: request(origin,
                '/api/patients/lookup', method='POST', body={'patient_id': args.sample_patient_id}, timeout=args.timeout),
                {200}, finding=True, missing_is_skip=True)
    # This fetches only one other-hospital object per available history; no values are printed.
    for owner, record_id in history_ids.items():
        target = next(site for site in ['1', '2', '3'] if site != owner)
        origin = getattr(args, 'hospital' + target)
        results.check('Hospital ' + target + ' cannot read Hospital ' + owner + ' response ID',
            lambda o=origin, r=record_id: request(o, '/api/information-responses/' + r, timeout=args.timeout), {403, 404})
    if not history_ids:
        results.add('Cross-hospital response-ID access', 'SKIP', 'Create one legitimate synthetic-data response first, then rerun.')


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    default_root = Path(__file__).resolve().parents[1] if Path(__file__).parent.name == 'scripts' else Path.cwd()
    parser.add_argument('--project-root', type=Path, default=default_root)
    parser.add_argument('--cert-dir', type=Path)
    parser.add_argument('--broker', default='https://localhost:8443')
    parser.add_argument('--dashboard', default='https://localhost:9443')
    for site, port in [('1', 8082), ('2', 8083), ('3', 8084)]:
        parser.add_argument('--hospital' + site, default='http://localhost:' + str(port))
    parser.add_argument('--local-only', action='store_true', help='Skip broker TLS checks; test the hospital workspaces only')
    parser.add_argument('--sample-patient-id', help='An existing synthetic patient ID; returned values are never printed')
    parser.add_argument('--sample-site', choices=['1', '2', '3'], default='1')
    parser.add_argument('--timeout', type=float, default=5)
    parser.add_argument('--output', type=Path)
    args = parser.parse_args(argv)
    if not 0 < args.timeout <= 30:
        parser.error('--timeout must be greater than 0 and at most 30 seconds')
    for name in ['broker', 'dashboard', 'hospital1', 'hospital2', 'hospital3']:
        parsed = urlsplit(getattr(args, name))
        if parsed.scheme not in {'http', 'https'} or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment or parsed.path not in {'', '/'}:
            parser.error('Each target must be an origin URL without credentials, path or query')
    if urlsplit(args.broker).scheme != 'https' or urlsplit(args.dashboard).scheme != 'https':
        parser.error('Broker and dashboard targets must use HTTPS')
    args.project_root = args.project_root.resolve()
    args.cert_dir = (args.cert_dir or args.project_root / 'certs' / 'unified').resolve()
    args.output = (args.output or args.project_root / '.test-artifacts' / 'security_report.json').resolve()
    return args


def main(argv=None):
    args = parse_args(argv)
    results = Results()
    print('PPRL read-only security smoke checks. Use only your own synthetic-data deployment.')
    if not args.local_only:
        broker_checks(args, results)
    portal_checks(args, results)
    counts = dict(Counter(item['status'] for item in results.items))
    report = {'generated_at': datetime.now(timezone.utc).isoformat(), 'counts': counts, 'checks': results.items,
              'scope': 'Read-only local API checks. No stress test, browser XSS execution, or full penetration test.'}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2), encoding='utf-8')
    print('Summary:', ', '.join(f'{key}={value}' for key, value in sorted(counts.items())))
    print('Report:', args.output)
    if counts.get('ERROR'):
        return 2
    return 1 if counts.get('FAIL') or counts.get('FINDING') else 0


if __name__ == '__main__':
    sys.exit(main())
