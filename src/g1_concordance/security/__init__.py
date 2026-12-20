"""Security primitives: JCS canonicalization, Ed25519 signing, encrypted secrets, console auth."""

from g1_concordance.security.auth import ConsoleAuthManager
from g1_concordance.security.jcs import jcs_dumps, jcs_dumps_bytes
from g1_concordance.security.secrets_store import (
    LocalSecretsStore,
    SecretsStoreError,
    UnlockMetadata,
)
from g1_concordance.security.signing import (
    SigningKeyPair,
    VerificationResult,
    compute_key_fingerprint,
    generate_keypair,
    load_or_create_project_keypair,
    rotate_project_keypair,
    sign_canonical_payload,
    sign_coverage_statement,
    verify_canonical_envelope,
    verify_coverage_statement_dict,
)

__all__ = [
    "ConsoleAuthManager",
    "LocalSecretsStore",
    "SecretsStoreError",
    "SigningKeyPair",
    "UnlockMetadata",
    "VerificationResult",
    "compute_key_fingerprint",
    "generate_keypair",
    "jcs_dumps",
    "jcs_dumps_bytes",
    "load_or_create_project_keypair",
    "rotate_project_keypair",
    "sign_canonical_payload",
    "sign_coverage_statement",
    "verify_canonical_envelope",
    "verify_coverage_statement_dict",
]
