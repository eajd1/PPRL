"""Independent verification of experimental application certificate profiles.

CRLs and roots must be provisioned independently of the broker. Callers must
persist CRL checkpoints to detect rollback; distribution is out of band.
"""
from datetime import datetime, timezone

from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.x509.verification import ExtensionPolicy, PolicyBuilder, Store, VerificationError

from ..certificate_profiles import validate_profile


def verify_application_certificate(certificate, *, hospital_id, purpose, roots, intermediates, crls, now=None, crl_checkpoint=None):
    """Return (RSA public key, DER fingerprint) only after complete checks.

    Revocation data must cover each non-root certificate's issuer. Delta and
    indirect CRLs are rejected; their semantics are not implemented here.
    """
    if purpose not in {"encryption", "signing"} or not str(hospital_id).isascii() or not str(hospital_id).isdigit():
        raise ValueError("Invalid expected identity or purpose")
    if not roots or not crls:
        raise ValueError("Trusted roots and current CRLs are required")
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        raise ValueError("Verification time must be timezone-aware")
    try:
        verifier = (PolicyBuilder().store(Store(roots)).time(now)
                    .extension_policies(ee_policy=ExtensionPolicy.permit_all(),
                                        ca_policy=ExtensionPolicy.webpki_defaults_ca())
                    .build_client_verifier())
        chain = verifier.verify(certificate, intermediates).chain
        if len(chain) < 2:
            raise ValueError("Application certificate cannot be a trust anchor")
        key = validate_profile(certificate, hospital_id, purpose)
        for child, issuer in zip(chain, chain[1:]):
            issuer_usage = issuer.extensions.get_extension_for_class(x509.KeyUsage).value
            if not issuer_usage.crl_sign:
                raise ValueError("Certificate issuer is not authorized to sign CRLs")
            matching = [crl for crl in crls if crl.issuer == issuer.subject]
            valid_crls = []
            for crl in matching:
                if (crl.last_update_utc > now or crl.next_update_utc is None or crl.next_update_utc <= now
                        or not crl.is_signature_valid(issuer.public_key())):
                    continue
                if any(isinstance(ext.value, (x509.DeltaCRLIndicator, x509.IssuingDistributionPoint))
                       or (ext.critical and not isinstance(ext.value, (x509.CRLNumber, x509.AuthorityKeyIdentifier)))
                       for ext in crl.extensions):
                    continue
                if any(isinstance(ext.value, x509.CertificateIssuer) or ext.critical
                       for entry in crl for ext in entry.extensions):
                    continue
                valid_crls.append(crl)
            if len(valid_crls) != 1:
                raise ValueError("Exactly one current full CRL per issuer is required")
            active_crl = valid_crls[0]
            number = active_crl.extensions.get_extension_for_class(x509.CRLNumber).value.crl_number
            if not 0 <= number <= 2147483647:
                raise ValueError("Unsupported CRL number")
            if crl_checkpoint is not None:
                crl_checkpoint(issuer.fingerprint(hashes.SHA256()).hex(), number, active_crl.last_update_utc,
                               active_crl.fingerprint(hashes.SHA256()).hex())
            if active_crl.get_revoked_certificate_by_serial_number(child.serial_number) is not None:
                raise ValueError("Application certificate or issuer has been revoked")
        return key, certificate.fingerprint(hashes.SHA256()).hex()
    except (VerificationError, x509.ExtensionNotFound, x509.DuplicateExtension) as exc:
        raise ValueError("Application certificate validation failed") from exc
