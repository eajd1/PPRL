"""Application certificate profile identifiers shared by issuer and validators.

The default arc is for synthetic demonstrations only. A deployment must supply
an OID arc controlled by its organisation to all issuers, brokers and adapters.
"""
import os
import re
from cryptography.x509.oid import ObjectIdentifier
from cryptography import x509
from cryptography.hazmat.primitives.asymmetric import rsa

# The private enterprise number is controlled by the deploying organisation.
# Only digits and canonical dot-separated arcs are accepted to avoid ambiguous
# configuration; ownership is an administrative responsibility.
OID_BASE = os.environ.get("PPRL_APPLICATION_OID_BASE", "1.3.6.1.4.1.55555")
if not re.fullmatch(r"1\.3\.6\.1\.4\.1\.[1-9][0-9]*(?:\.(?:0|[1-9][0-9]*))*", OID_BASE):
    raise ValueError("PPRL_APPLICATION_OID_BASE must be a canonical private enterprise OID")
ENCRYPTION_EKU = ObjectIdentifier(f"{OID_BASE}.1.1")
SIGNING_EKU = ObjectIdentifier(f"{OID_BASE}.1.2")
ENCRYPTION_POLICY = ObjectIdentifier(f"{OID_BASE}.2.1")
SIGNING_POLICY = ObjectIdentifier(f"{OID_BASE}.2.2")
HOSPITAL_URI_PREFIX = "urn:pprl:hospital:"


def validate_profile(certificate, hospital_id, purpose):
    """Check signed leaf contents; this does not authenticate the issuer."""
    if purpose not in {"encryption", "signing"} or not str(hospital_id).isascii() or not str(hospital_id).isdigit():
        raise ValueError("Invalid expected identity or purpose")
    try:
        supported_critical = (x509.BasicConstraints, x509.KeyUsage, x509.ExtendedKeyUsage,
                              x509.SubjectAlternativeName, x509.SubjectKeyIdentifier,
                              x509.AuthorityKeyIdentifier, x509.CertificatePolicies)
        if any(extension.critical and not isinstance(extension.value, supported_critical)
               for extension in certificate.extensions):
            raise ValueError("Unsupported critical application certificate extension")
        constraints = certificate.extensions.get_extension_for_class(x509.BasicConstraints)
        usage = certificate.extensions.get_extension_for_class(x509.KeyUsage)
        eku = certificate.extensions.get_extension_for_class(x509.ExtendedKeyUsage)
        policies = certificate.extensions.get_extension_for_class(x509.CertificatePolicies).value
        san = certificate.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        expected_eku = ENCRYPTION_EKU if purpose == "encryption" else SIGNING_EKU
        expected_policy = ENCRYPTION_POLICY if purpose == "encryption" else SIGNING_POLICY
        if (not constraints.critical or constraints.value.ca or not usage.critical or not eku.critical
                or list(eku.value) != [expected_eku]
                or [p.policy_identifier for p in policies] != [expected_policy]
                or list(san) != [x509.UniformResourceIdentifier(HOSPITAL_URI_PREFIX + str(hospital_id))]):
            raise ValueError("Application certificate profile or hospital identity is invalid")
        bits = usage.value
        if (bits.digital_signature != (purpose == "signing") or bits.key_encipherment != (purpose == "encryption")
                or bits.content_commitment or bits.data_encipherment or bits.key_agreement
                or bits.key_cert_sign or bits.crl_sign):
            raise ValueError("Application certificate key usage is invalid")
        key = certificate.public_key()
        if not isinstance(key, rsa.RSAPublicKey) or not 3072 <= key.key_size <= 8192:
            raise ValueError("Unsupported application public key")
        return key
    except (x509.ExtensionNotFound, x509.DuplicateExtension) as exc:
        raise ValueError("Application certificate profile is incomplete") from exc
