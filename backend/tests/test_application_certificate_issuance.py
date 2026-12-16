import importlib.util
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from src.certificate_profiles import ENCRYPTION_EKU, SIGNING_EKU
from src.hospital.application_certificates import verify_application_certificate


def test_application_profile_oid_is_configurable_and_rejects_invalid_values():
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1]),
           "PPRL_APPLICATION_OID_BASE": "1.3.6.1.4.1.12345.99"}
    command = [sys.executable, "-c", "from src.certificate_profiles import ENCRYPTION_EKU, SIGNING_POLICY; "
               "assert ENCRYPTION_EKU.dotted_string == '1.3.6.1.4.1.12345.99.1.1'; "
               "assert SIGNING_POLICY.dotted_string == '1.3.6.1.4.1.12345.99.2.2'"]
    subprocess.run(command, env=env, check=True, capture_output=True)
    for invalid in ("", "1.2.3", "1.3.6.1.4.1.0", "1.3.6.1.4.1.123.01"):
        env["PPRL_APPLICATION_OID_BASE"] = invalid
        result = subprocess.run(command, env=env, capture_output=True)
        assert result.returncode != 0


@pytest.fixture(scope="module")
def issued():
    path = Path(__file__).resolve().parents[2] / "scripts/issue_application_certificate.py"
    spec = importlib.util.spec_from_file_location("issue_application_certificate", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    ca_key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    app_key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Synthetic CA")])
    now = datetime.now(timezone.utc)
    ca = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(ca_key.public_key())
          .serial_number(x509.random_serial_number()).not_valid_before(now-timedelta(days=1))
          .not_valid_after(now+timedelta(days=100)).add_extension(x509.BasicConstraints(ca=True, path_length=0), True)
          .add_extension(x509.KeyUsage(digital_signature=False, content_commitment=False, key_encipherment=False,
              data_encipherment=False, key_agreement=False, key_cert_sign=True, crl_sign=True,
              encipher_only=False, decipher_only=False), True).sign(ca_key, hashes.SHA256()))
    csr = x509.CertificateSigningRequestBuilder().subject_name(name).sign(app_key, hashes.SHA256())
    return module, ca, ca_key, csr


@pytest.mark.parametrize("purpose,eku", [("encryption", ENCRYPTION_EKU), ("signing", SIGNING_EKU)])
def test_issuance_sets_distinct_purpose_and_signed_identity(issued, purpose, eku):
    module, ca, ca_key, csr = issued
    cert = x509.load_pem_x509_certificate(module.issue(csr.public_bytes(serialization.Encoding.PEM),
        ca.public_bytes(serialization.Encoding.PEM), ca_key.private_bytes(serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8, serialization.NoEncryption()), "42", purpose))
    usages = cert.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
    assert list(usages) == [eku] and ExtendedKeyUsageOID.CLIENT_AUTH not in usages
    assert cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value.get_values_for_type(
        x509.UniformResourceIdentifier) == ["urn:pprl:hospital:42"]
    usage = cert.extensions.get_extension_for_class(x509.KeyUsage).value
    assert usage.key_encipherment == (purpose == "encryption")
    assert usage.digital_signature == (purpose == "signing")
    cert.verify_directly_issued_by(ca)


def test_issuance_rejects_weak_public_key(issued):
    module, ca, ca_key, _ = issued
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    csr = x509.CertificateSigningRequestBuilder().subject_name(ca.subject).sign(key, hashes.SHA256())
    with pytest.raises(ValueError, match="3072"):
        module.issue(csr.public_bytes(serialization.Encoding.PEM), ca.public_bytes(serialization.Encoding.PEM),
            ca_key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                 serialization.NoEncryption()), "42", "signing")


@pytest.mark.parametrize("purpose", ["encryption", "signing"])
def test_certificate_chain_identity_purpose_and_crl(issued, purpose):
    module, ca, ca_key, csr = issued
    cert = x509.load_pem_x509_certificate(module.issue(csr.public_bytes(serialization.Encoding.PEM),
        ca.public_bytes(serialization.Encoding.PEM), ca_key.private_bytes(serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8, serialization.NoEncryption()), "42", purpose))
    now = datetime.now(timezone.utc)
    def crl(revoked=False, expired=False):
        builder = (x509.CertificateRevocationListBuilder().issuer_name(ca.subject)
                   .last_update(now-timedelta(days=2)).next_update(now-timedelta(days=1) if expired else now+timedelta(days=1))
                   .add_extension(x509.CRLNumber(1), critical=False))
        if revoked:
            builder = builder.add_revoked_certificate(x509.RevokedCertificateBuilder()
                .serial_number(cert.serial_number).revocation_date(now-timedelta(minutes=1)).build())
        return builder.sign(ca_key, hashes.SHA256())
    options = dict(hospital_id="42", purpose=purpose, roots=[ca], intermediates=[], crls=[crl()])
    _, fingerprint = verify_application_certificate(cert, **options)
    assert fingerprint == cert.fingerprint(hashes.SHA256()).hex()
    for change in ({"hospital_id": "43"}, {"purpose": "signing" if purpose == "encryption" else "encryption"},
                   {"crls": []}, {"crls": [crl(expired=True)]}, {"crls": [crl(revoked=True)]},
                   {"now": now + timedelta(days=95)}):
        with pytest.raises(ValueError):
            verify_application_certificate(cert, **{**options, **change})
    other_key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    wrong_crl = (x509.CertificateRevocationListBuilder().issuer_name(ca.subject)
                 .last_update(now-timedelta(minutes=1)).next_update(now+timedelta(days=1))
                 .sign(other_key, hashes.SHA256()))
    with pytest.raises(ValueError):
        verify_application_certificate(cert, **{**options, "crls": [wrong_crl]})


def test_offline_crl_issuer_and_persistent_rollback_checkpoint(issued, tmp_path):
    from src.hospital.database import HospitalStore
    module, ca, ca_key, csr = issued
    spec = importlib.util.spec_from_file_location("issue_application_crl", Path(__file__).resolve().parents[2] / "scripts/issue_application_crl.py")
    issuer = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(issuer)
    ca_pem = ca.public_bytes(serialization.Encoding.PEM)
    key_pem = ca_key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    cert = x509.load_pem_x509_certificate(module.issue(csr.public_bytes(serialization.Encoding.PEM), ca_pem, key_pem, "42", "encryption"))
    crl1 = x509.load_pem_x509_crl(issuer.issue_crl(ca_pem, key_pem, 1, []))
    crl2 = x509.load_pem_x509_crl(issuer.issue_crl(ca_pem, key_pem, 2, []))
    url = "sqlite:///" + str(tmp_path / "checkpoints.db")
    store = HospitalStore(url, hospital_id="42")
    options = dict(hospital_id="42", purpose="encryption", roots=[ca], intermediates=[], crl_checkpoint=store.checkpoint_crl)
    verify_application_certificate(cert, crls=[crl1], **options)
    verify_application_certificate(cert, crls=[crl2], **options)
    store.close()
    store = HospitalStore(url, hospital_id="42")
    options["crl_checkpoint"] = store.checkpoint_crl
    with pytest.raises(ValueError, match="rollback"):
        verify_application_certificate(cert, crls=[crl1], **options)
    revoked = x509.load_pem_x509_crl(issuer.issue_crl(ca_pem, key_pem, 3, [format(cert.serial_number, "x")]))
    with pytest.raises(ValueError, match="revoked"):
        verify_application_certificate(cert, crls=[revoked], **options)
    store.close()


def test_untrusted_or_modified_certificate_is_rejected(issued):
    module, ca, ca_key, csr = issued
    ca_pem = ca.public_bytes(serialization.Encoding.PEM)
    key_pem = ca_key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    cert = x509.load_pem_x509_certificate(module.issue(csr.public_bytes(serialization.Encoding.PEM), ca_pem, key_pem, "42", "encryption"))
    now = datetime.now(timezone.utc)
    crl = (x509.CertificateRevocationListBuilder().issuer_name(ca.subject).last_update(now-timedelta(minutes=1))
           .next_update(now+timedelta(days=1)).add_extension(x509.CRLNumber(1), False).sign(ca_key, hashes.SHA256()))
    other_key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    other_root = (x509.CertificateBuilder().subject_name(ca.subject).issuer_name(ca.subject).public_key(other_key.public_key())
        .serial_number(x509.random_serial_number()).not_valid_before(now-timedelta(days=1))
        .not_valid_after(now+timedelta(days=30)).add_extension(x509.BasicConstraints(ca=True, path_length=0), True)
        .add_extension(x509.KeyUsage(digital_signature=False, content_commitment=False, key_encipherment=False,
            data_encipherment=False, key_agreement=False, key_cert_sign=True, crl_sign=True,
            encipher_only=False, decipher_only=False), True).sign(other_key, hashes.SHA256()))
    options = dict(hospital_id="42", purpose="encryption", roots=[ca], intermediates=[], crls=[crl])
    with pytest.raises(ValueError):
        verify_application_certificate(cert, **{**options, "roots": [other_root]})
    der = bytearray(cert.public_bytes(serialization.Encoding.DER))
    der[-1] ^= 1
    modified = x509.load_der_x509_certificate(bytes(der))
    with pytest.raises(ValueError):
        verify_application_certificate(modified, **options)


def test_intermediate_chain_requires_current_crl_for_each_issuer(issued):
    module, _, _, csr = issued
    now = datetime.now(timezone.utc)
    root_key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    intermediate_key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    root_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "synthetic root")])
    intermediate_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "synthetic intermediate")])
    usage = x509.KeyUsage(digital_signature=False, content_commitment=False, key_encipherment=False,
        data_encipherment=False, key_agreement=False, key_cert_sign=True, crl_sign=True,
        encipher_only=False, decipher_only=False)
    def ca(subject, issuer, public_key, signer, path_length):
        return (x509.CertificateBuilder().subject_name(subject).issuer_name(issuer).public_key(public_key)
            .serial_number(x509.random_serial_number()).not_valid_before(now-timedelta(days=1))
            .not_valid_after(now+timedelta(days=60)).add_extension(x509.BasicConstraints(ca=True, path_length=path_length), True)
            .add_extension(usage, True).add_extension(x509.SubjectKeyIdentifier.from_public_key(public_key), False)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(signer.public_key()), False)
            .sign(signer, hashes.SHA256()))
    root = ca(root_name, root_name, root_key.public_key(), root_key, 1)
    intermediate = ca(intermediate_name, root_name, intermediate_key.public_key(), root_key, 0)
    pem = module.issue(csr.public_bytes(serialization.Encoding.PEM), intermediate.public_bytes(serialization.Encoding.PEM),
        intermediate_key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                       serialization.NoEncryption()), "42", "encryption")
    leaf = x509.load_pem_x509_certificate(pem)
    def crl(name, key, revoked=None):
        builder = (x509.CertificateRevocationListBuilder().issuer_name(name).last_update(now-timedelta(minutes=1))
                   .next_update(now+timedelta(days=1)).add_extension(x509.CRLNumber(1), False))
        if revoked is not None:
            builder = builder.add_revoked_certificate(x509.RevokedCertificateBuilder().serial_number(revoked)
                                                       .revocation_date(now-timedelta(minutes=1)).build())
        return builder.sign(key, hashes.SHA256())
    root_crl, intermediate_crl = crl(root_name, root_key), crl(intermediate_name, intermediate_key)
    options = dict(hospital_id="42", purpose="encryption", roots=[root], intermediates=[intermediate])
    verify_application_certificate(leaf, crls=[root_crl, intermediate_crl], **options)
    with pytest.raises(ValueError):
        verify_application_certificate(leaf, crls=[intermediate_crl], **options)
    with pytest.raises(ValueError, match="revoked"):
        verify_application_certificate(leaf, crls=[crl(root_name, root_key, intermediate.serial_number), intermediate_crl], **options)
