"""Ed25519 signing and verification over RFC 8785 (JCS) canonical JSON.

Claims discipline:
An embedded public key makes a coverage statement tamper-evident (verifies
against that key) and identity-authenticated only for a verifier who already
trusts the key fingerprint.
"""

from __future__ import annotations

import base64
import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)

from g1_concordance.models import (
    CoverageStatementPayload,
    SignatureBlock,
    SignedCoverageStatement,
)
from g1_concordance.security.jcs import jcs_dumps_bytes


@dataclass(frozen=True)
class SigningKeyPair:
    private_key_pem: bytes
    public_key_pem: str
    fingerprint: str


@dataclass(frozen=True)
class VerificationResult:
    valid: bool
    tamper_evident_ok: bool
    fingerprint: str
    trusted_fingerprint_matched: bool | None
    reason: str


def compute_key_fingerprint(public_key_pem: str | bytes) -> str:
    """Compute SHA-256 hex fingerprint of the public key DER bytes."""
    pem_bytes = public_key_pem.encode("utf-8") if isinstance(public_key_pem, str) else public_key_pem
    pub = serialization.load_pem_public_key(pem_bytes)
    der = pub.public_bytes(
        encoding=serialization.Encoding.DER,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    return hashlib.sha256(der).hexdigest()


def generate_keypair() -> SigningKeyPair:
    """Generate a new Ed25519 keypair."""
    priv = Ed25519PrivateKey.generate()
    priv_pem = priv.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    pub_pem = (
        priv.public_key()
        .public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        .decode("utf-8")
    )
    return SigningKeyPair(
        private_key_pem=priv_pem,
        public_key_pem=pub_pem,
        fingerprint=compute_key_fingerprint(pub_pem),
    )


def load_or_create_project_keypair(keys_dir: Path) -> SigningKeyPair:
    """Load active project Ed25519 keypair from local directory or create on first run."""
    keys_dir.mkdir(parents=True, exist_ok=True)
    priv_path = keys_dir / "active_ed25519.key"
    pub_path = keys_dir / "active_ed25519.pub.pem"

    if priv_path.exists() and pub_path.exists():
        priv_pem = priv_path.read_bytes()
        pub_pem = pub_path.read_text(encoding="utf-8")
        return SigningKeyPair(
            private_key_pem=priv_pem,
            public_key_pem=pub_pem,
            fingerprint=compute_key_fingerprint(pub_pem),
        )

    kp = generate_keypair()
    priv_path.write_bytes(kp.private_key_pem)
    pub_path.write_text(kp.public_key_pem, encoding="utf-8")
    # Archive public key by fingerprint so verification survives rotation
    (keys_dir / f"{kp.fingerprint}.pub.pem").write_text(kp.public_key_pem, encoding="utf-8")
    return kp


def rotate_project_keypair(keys_dir: Path) -> tuple[SigningKeyPair, str | None]:
    """Rotate the active project signing keypair while retaining prior public keys."""
    keys_dir.mkdir(parents=True, exist_ok=True)
    pub_path = keys_dir / "active_ed25519.pub.pem"
    old_fingerprint: str | None = None
    if pub_path.exists():
        old_pub = pub_path.read_text(encoding="utf-8")
        old_fingerprint = compute_key_fingerprint(old_pub)
        (keys_dir / f"{old_fingerprint}.pub.pem").write_text(old_pub, encoding="utf-8")

    new_kp = generate_keypair()
    (keys_dir / "active_ed25519.key").write_bytes(new_kp.private_key_pem)
    pub_path.write_text(new_kp.public_key_pem, encoding="utf-8")
    (keys_dir / f"{new_kp.fingerprint}.pub.pem").write_text(
        new_kp.public_key_pem, encoding="utf-8"
    )
    return new_kp, old_fingerprint


def sign_canonical_payload(
    payload: dict[str, Any],
    keypair: SigningKeyPair,
) -> SignatureBlock:
    """Sign any canonicalizable dict payload with Ed25519 over RFC 8785 (JCS).

    Single shared signing code path used by both Coverage Statements and
    Ontology Build Pack manifests.
    """
    canonical = jcs_dumps_bytes(payload)
    priv = serialization.load_pem_private_key(keypair.private_key_pem, password=None)
    if not isinstance(priv, Ed25519PrivateKey):
        raise TypeError("Signing key must be Ed25519")
    sig = priv.sign(canonical)
    return SignatureBlock(
        algorithm="Ed25519",
        canonicalization="RFC8785-JCS",
        key_fingerprint=keypair.fingerprint,
        public_key_pem=keypair.public_key_pem,
        signature_b64=base64.b64encode(sig).decode("ascii"),
    )


def verify_canonical_envelope(
    document: dict[str, Any],
    *,
    payload_key: str,
    trusted_fingerprint: str | None = None,
) -> VerificationResult:
    """Verify an Ed25519 + RFC 8785 (JCS) signed JSON envelope.

    Single shared verification code path used by both Coverage Statements and
    Ontology Build Pack manifests.
    """
    try:
        payload = document[payload_key]
        sig_block = document["signature"]
        pub_pem: str = sig_block["public_key_pem"]
        claimed_fp: str = sig_block["key_fingerprint"]
        sig_bytes = base64.b64decode(sig_block["signature_b64"])
    except (KeyError, TypeError, ValueError) as exc:
        return VerificationResult(
            valid=False,
            tamper_evident_ok=False,
            fingerprint="",
            trusted_fingerprint_matched=False if trusted_fingerprint else None,
            reason=f"Malformed signed envelope: {exc}",
        )

    actual_fp = compute_key_fingerprint(pub_pem)
    if actual_fp != claimed_fp:
        return VerificationResult(
            valid=False,
            tamper_evident_ok=False,
            fingerprint=actual_fp,
            trusted_fingerprint_matched=False if trusted_fingerprint else None,
            reason="Embedded public key does not match claimed key_fingerprint",
        )

    pub = serialization.load_pem_public_key(pub_pem.encode("utf-8"))
    if not isinstance(pub, Ed25519PublicKey):
        return VerificationResult(
            valid=False,
            tamper_evident_ok=False,
            fingerprint=actual_fp,
            trusted_fingerprint_matched=False if trusted_fingerprint else None,
            reason="Embedded key is not Ed25519",
        )

    canonical = jcs_dumps_bytes(payload)
    try:
        pub.verify(sig_bytes, canonical)
    except InvalidSignature:
        return VerificationResult(
            valid=False,
            tamper_evident_ok=False,
            fingerprint=actual_fp,
            trusted_fingerprint_matched=False if trusted_fingerprint else None,
            reason="Ed25519 signature verification failed (payload modified or wrong key)",
        )

    trusted_match: bool | None = None
    if trusted_fingerprint is not None:
        trusted_match = actual_fp.lower() == trusted_fingerprint.strip().lower()
        if not trusted_match:
            return VerificationResult(
                valid=False,
                tamper_evident_ok=True,
                fingerprint=actual_fp,
                trusted_fingerprint_matched=False,
                reason="Signature is tamper-evident against embedded key, but fingerprint does not match trusted_fingerprint",
            )

    return VerificationResult(
        valid=True,
        tamper_evident_ok=True,
        fingerprint=actual_fp,
        trusted_fingerprint_matched=trusted_match,
        reason="Verified Ed25519 signature over RFC 8785 JCS canonical JSON",
    )


def sign_coverage_statement(
    payload: CoverageStatementPayload,
    keypair: SigningKeyPair,
) -> SignedCoverageStatement:
    """Sign a coverage statement payload via the shared Ed25519 + RFC 8785 JCS helper."""
    sig_block = sign_canonical_payload(payload.model_dump(mode="json"), keypair)
    return SignedCoverageStatement(schema_version="1.0.0", statement=payload, signature=sig_block)


def verify_coverage_statement_dict(
    document: dict[str, Any],
    trusted_fingerprint: str | None = None,
) -> VerificationResult:
    """Verify a signed coverage statement JSON document via the shared verifier."""
    return verify_canonical_envelope(
        document, payload_key="statement", trusted_fingerprint=trusted_fingerprint
    )
