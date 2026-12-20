"""Dual-signing (Ed25519 + ML-DSA-65 / FIPS 204) over RFC 8785 (JCS) canonical JSON.

Single shared signing and verification path used by both Coverage Statements
and Ontology Build Pack manifests.

Claims discipline:
- An embedded public key makes a document tamper-evident (verifies against that
  key) and identity-authenticated only for a verifier who already trusts the
  key fingerprint.
- Documents signed with both Ed25519 and ML-DSA-65 (FIPS 204) are reported as
  ``dual-signed (Ed25519 + ML-DSA-65)`` ONLY when BOTH signatures verify.
- Pre-change Ed25519-only documents remain verifiable and are reported as
  ``single-signed``.
"""

from __future__ import annotations

import base64
import hashlib
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from dilithium_py.ml_dsa import ML_DSA_65

from g1_concordance.models import (
    CoverageStatementPayload,
    SignatureBlock,
    SignedCoverageStatement,
)
from g1_concordance.security.jcs import jcs_dumps_bytes

DUAL_SIGNED_LABEL = "dual-signed (Ed25519 + ML-DSA-65)"
SINGLE_SIGNED_LABEL = "single-signed"
INVALID_SIGNATURE_LABEL = "invalid"


@dataclass(frozen=True)
class SigningKeyPair:
    private_key_pem: bytes
    public_key_pem: str
    fingerprint: str
    mldsa65_private_key: bytes = b""
    mldsa65_public_key: bytes = b""
    mldsa65_fingerprint: str = ""


@dataclass(frozen=True)
class VerificationResult:
    valid: bool
    tamper_evident_ok: bool
    fingerprint: str
    trusted_fingerprint_matched: bool | None
    reason: str
    signature_status: str = SINGLE_SIGNED_LABEL
    dual_verified: bool = False
    ed25519_valid: bool = False
    mldsa65_valid: bool | None = None
    mldsa65_fingerprint: str | None = None
    verified_algorithms: tuple[str, ...] = ()


def compute_key_fingerprint(public_key_pem: str | bytes) -> str:
    """Compute SHA-256 hex fingerprint of the Ed25519 public key DER bytes."""
    pem_bytes = public_key_pem.encode("utf-8") if isinstance(public_key_pem, str) else public_key_pem
    pub = serialization.load_pem_public_key(pem_bytes)
    der = pub.public_bytes(
        encoding=serialization.Encoding.DER,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    return hashlib.sha256(der).hexdigest()


def compute_mldsa65_fingerprint(public_key_bytes: bytes) -> str:
    """Compute SHA-256 hex fingerprint of the raw ML-DSA-65 (FIPS 204) public key bytes."""
    return hashlib.sha256(public_key_bytes).hexdigest()


def _restrict_private_key_permissions(path: Path) -> None:
    """Apply owner-only (0600) permissions on POSIX filesystems (best-effort on Windows)."""
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def generate_keypair() -> SigningKeyPair:
    """Generate a new dual-signing keypair (Ed25519 + ML-DSA-65 / FIPS 204)."""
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
    mldsa_pk, mldsa_sk = ML_DSA_65.keygen()
    return SigningKeyPair(
        private_key_pem=priv_pem,
        public_key_pem=pub_pem,
        fingerprint=compute_key_fingerprint(pub_pem),
        mldsa65_private_key=mldsa_sk,
        mldsa65_public_key=mldsa_pk,
        mldsa65_fingerprint=compute_mldsa65_fingerprint(mldsa_pk),
    )


def load_or_create_project_keypair(keys_dir: Path) -> SigningKeyPair:
    """Load active project Ed25519 + ML-DSA-65 keypairs from local directory or create on first run."""
    keys_dir.mkdir(parents=True, exist_ok=True)
    priv_path = keys_dir / "active_ed25519.key"
    pub_path = keys_dir / "active_ed25519.pub.pem"
    mldsa_priv_path = keys_dir / "active_mldsa65.key"
    mldsa_pub_path = keys_dir / "active_mldsa65.pub"

    if priv_path.exists() and pub_path.exists():
        priv_pem = priv_path.read_bytes()
        pub_pem = pub_path.read_text(encoding="utf-8")
        ed_fp = compute_key_fingerprint(pub_pem)
    else:
        fresh = generate_keypair()
        priv_pem = fresh.private_key_pem
        pub_pem = fresh.public_key_pem
        ed_fp = fresh.fingerprint
        priv_path.write_bytes(priv_pem)
        _restrict_private_key_permissions(priv_path)
        pub_path.write_text(pub_pem, encoding="utf-8")
        (keys_dir / f"{ed_fp}.pub.pem").write_text(pub_pem, encoding="utf-8")
        mldsa_priv_path.write_bytes(fresh.mldsa65_private_key)
        _restrict_private_key_permissions(mldsa_priv_path)
        mldsa_pub_path.write_bytes(fresh.mldsa65_public_key)
        (keys_dir / f"{fresh.mldsa65_fingerprint}.mldsa65.pub").write_bytes(
            fresh.mldsa65_public_key
        )
        return fresh

    if mldsa_priv_path.exists() and mldsa_pub_path.exists():
        mldsa_sk = mldsa_priv_path.read_bytes()
        mldsa_pk = mldsa_pub_path.read_bytes()
    else:
        mldsa_pk, mldsa_sk = ML_DSA_65.keygen()
        mldsa_priv_path.write_bytes(mldsa_sk)
        _restrict_private_key_permissions(mldsa_priv_path)
        mldsa_pub_path.write_bytes(mldsa_pk)
        (keys_dir / f"{compute_mldsa65_fingerprint(mldsa_pk)}.mldsa65.pub").write_bytes(mldsa_pk)

    return SigningKeyPair(
        private_key_pem=priv_pem,
        public_key_pem=pub_pem,
        fingerprint=ed_fp,
        mldsa65_private_key=mldsa_sk,
        mldsa65_public_key=mldsa_pk,
        mldsa65_fingerprint=compute_mldsa65_fingerprint(mldsa_pk),
    )


def rotate_project_keypair(keys_dir: Path) -> tuple[SigningKeyPair, str | None]:
    """Rotate the active project Ed25519 + ML-DSA-65 keypairs while retaining prior public keys."""
    keys_dir.mkdir(parents=True, exist_ok=True)
    pub_path = keys_dir / "active_ed25519.pub.pem"
    mldsa_pub_path = keys_dir / "active_mldsa65.pub"
    old_fingerprint: str | None = None
    if pub_path.exists():
        old_pub = pub_path.read_text(encoding="utf-8")
        old_fingerprint = compute_key_fingerprint(old_pub)
        (keys_dir / f"{old_fingerprint}.pub.pem").write_text(old_pub, encoding="utf-8")
    if mldsa_pub_path.exists():
        old_mldsa_pub = mldsa_pub_path.read_bytes()
        old_mldsa_fp = compute_mldsa65_fingerprint(old_mldsa_pub)
        (keys_dir / f"{old_mldsa_fp}.mldsa65.pub").write_bytes(old_mldsa_pub)

    new_kp = generate_keypair()
    ed_priv_path = keys_dir / "active_ed25519.key"
    ed_priv_path.write_bytes(new_kp.private_key_pem)
    _restrict_private_key_permissions(ed_priv_path)
    pub_path.write_text(new_kp.public_key_pem, encoding="utf-8")
    (keys_dir / f"{new_kp.fingerprint}.pub.pem").write_text(
        new_kp.public_key_pem, encoding="utf-8"
    )

    mldsa_priv_path = keys_dir / "active_mldsa65.key"
    mldsa_priv_path.write_bytes(new_kp.mldsa65_private_key)
    _restrict_private_key_permissions(mldsa_priv_path)
    mldsa_pub_path.write_bytes(new_kp.mldsa65_public_key)
    (keys_dir / f"{new_kp.mldsa65_fingerprint}.mldsa65.pub").write_bytes(
        new_kp.mldsa65_public_key
    )
    return new_kp, old_fingerprint


def sign_canonical_payload(
    payload: dict[str, Any],
    keypair: SigningKeyPair,
) -> SignatureBlock:
    """Dual-sign any canonicalizable dict payload with Ed25519 + ML-DSA-65 over RFC 8785 (JCS).

    Single shared signing code path used by both Coverage Statements and
    Ontology Build Pack manifests.
    """
    canonical = jcs_dumps_bytes(payload)
    priv = serialization.load_pem_private_key(keypair.private_key_pem, password=None)
    if not isinstance(priv, Ed25519PrivateKey):
        raise TypeError("Signing key must be Ed25519")
    ed_sig = priv.sign(canonical)

    if keypair.mldsa65_private_key and keypair.mldsa65_public_key:
        mldsa_sig = ML_DSA_65.sign(keypair.mldsa65_private_key, canonical)
        mldsa_fp = keypair.mldsa65_fingerprint or compute_mldsa65_fingerprint(
            keypair.mldsa65_public_key
        )
        return SignatureBlock(
            algorithm="Ed25519+ML-DSA-65",
            canonicalization="RFC8785-JCS",
            key_fingerprint=keypair.fingerprint,
            public_key_pem=keypair.public_key_pem,
            signature_b64=base64.b64encode(ed_sig).decode("ascii"),
            mldsa65_key_fingerprint=mldsa_fp,
            mldsa65_public_key_b64=base64.b64encode(keypair.mldsa65_public_key).decode("ascii"),
            mldsa65_signature_b64=base64.b64encode(mldsa_sig).decode("ascii"),
        )

    return SignatureBlock(
        algorithm="Ed25519",
        canonicalization="RFC8785-JCS",
        key_fingerprint=keypair.fingerprint,
        public_key_pem=keypair.public_key_pem,
        signature_b64=base64.b64encode(ed_sig).decode("ascii"),
    )


def verify_canonical_envelope(
    document: dict[str, Any],
    *,
    payload_key: str,
    trusted_fingerprint: str | None = None,
) -> VerificationResult:
    """Verify an Ed25519 (+ optional ML-DSA-65) RFC 8785 (JCS) signed JSON envelope.

    Single shared verification code path used by both Coverage Statements and
    Ontology Build Pack manifests.

    Verification semantics:
    - Reports ``dual-signed (Ed25519 + ML-DSA-65)`` ONLY when BOTH signatures verify.
    - A pre-change Ed25519-only document (``algorithm == "Ed25519"`` with no ML-DSA-65
      fields) verifies with ``valid=True`` and ``signature_status="single-signed"``.
    - A document claiming ``Ed25519+ML-DSA-65`` whose ML-DSA-65 signature is missing or
      invalid fails dual verification (``valid=False``, ``dual_verified=False``) and
      reports ``signature_status="single-signed"`` when Ed25519 still verified.
    - A tampered document fails both Ed25519 and ML-DSA-65 verifications.
    """
    try:
        payload = document[payload_key]
        sig_block = document["signature"]
        algorithm: str = str(sig_block.get("algorithm", "Ed25519"))
        pub_pem: str = sig_block["public_key_pem"]
        claimed_fp: str = sig_block["key_fingerprint"]
        ed_sig_bytes = base64.b64decode(sig_block["signature_b64"])
    except (KeyError, TypeError, ValueError) as exc:
        return VerificationResult(
            valid=False,
            tamper_evident_ok=False,
            fingerprint="",
            trusted_fingerprint_matched=False if trusted_fingerprint else None,
            reason=f"Malformed signed envelope: {exc}",
            signature_status=INVALID_SIGNATURE_LABEL,
        )

    actual_fp = compute_key_fingerprint(pub_pem)
    if actual_fp != claimed_fp:
        return VerificationResult(
            valid=False,
            tamper_evident_ok=False,
            fingerprint=actual_fp,
            trusted_fingerprint_matched=False if trusted_fingerprint else None,
            reason="Embedded Ed25519 public key does not match claimed key_fingerprint",
            signature_status=INVALID_SIGNATURE_LABEL,
        )

    pub = serialization.load_pem_public_key(pub_pem.encode("utf-8"))
    if not isinstance(pub, Ed25519PublicKey):
        return VerificationResult(
            valid=False,
            tamper_evident_ok=False,
            fingerprint=actual_fp,
            trusted_fingerprint_matched=False if trusted_fingerprint else None,
            reason="Embedded key is not Ed25519",
            signature_status=INVALID_SIGNATURE_LABEL,
        )

    canonical = jcs_dumps_bytes(payload)
    ed_ok = False
    try:
        pub.verify(ed_sig_bytes, canonical)
        ed_ok = True
    except InvalidSignature:
        ed_ok = False

    # Check ML-DSA-65 (FIPS 204) signature if present or claimed by algorithm
    mldsa_pk_b64 = sig_block.get("mldsa65_public_key_b64")
    mldsa_sig_b64 = sig_block.get("mldsa65_signature_b64")
    mldsa_claimed_fp = sig_block.get("mldsa65_key_fingerprint")
    claims_dual = "ML-DSA-65" in algorithm
    has_any_mldsa = any(v is not None for v in (mldsa_pk_b64, mldsa_sig_b64, mldsa_claimed_fp))

    mldsa_ok: bool | None = None
    mldsa_actual_fp: str | None = None
    mldsa_error: str | None = None

    if has_any_mldsa:
        if not (mldsa_pk_b64 and mldsa_sig_b64 and mldsa_claimed_fp):
            mldsa_ok = False
            mldsa_error = "Incomplete ML-DSA-65 signature block"
        else:
            try:
                mldsa_pk_bytes = base64.b64decode(mldsa_pk_b64)
                mldsa_sig_bytes = base64.b64decode(mldsa_sig_b64)
                mldsa_actual_fp = compute_mldsa65_fingerprint(mldsa_pk_bytes)
                if mldsa_actual_fp != mldsa_claimed_fp:
                    mldsa_ok = False
                    mldsa_error = "Embedded ML-DSA-65 public key does not match claimed mldsa65_key_fingerprint"
                else:
                    mldsa_ok = bool(ML_DSA_65.verify(mldsa_pk_bytes, canonical, mldsa_sig_bytes))
                    if not mldsa_ok:
                        mldsa_error = "ML-DSA-65 signature verification failed"
            except Exception as exc:
                mldsa_ok = False
                mldsa_error = f"ML-DSA-65 verification error: {exc}"
    elif claims_dual:
        mldsa_ok = False
        mldsa_error = "ML-DSA-65 signature missing from dual-signed envelope"

    verified_algs: list[str] = []
    if ed_ok:
        verified_algs.append("Ed25519")
    if mldsa_ok is True:
        verified_algs.append("ML-DSA-65")

    if not ed_ok:
        return VerificationResult(
            valid=False,
            tamper_evident_ok=False,
            fingerprint=actual_fp,
            trusted_fingerprint_matched=False if trusted_fingerprint else None,
            reason="Ed25519 signature verification failed (payload modified or wrong key)",
            signature_status=INVALID_SIGNATURE_LABEL,
            dual_verified=False,
            ed25519_valid=False,
            mldsa65_valid=mldsa_ok,
            mldsa65_fingerprint=mldsa_actual_fp,
            verified_algorithms=tuple(verified_algs),
        )

    # Ed25519 verified. Evaluate ML-DSA-65 & trusted_fingerprint.
    trusted_match: bool | None = None
    if trusted_fingerprint is not None:
        tf_norm = trusted_fingerprint.strip().lower()
        trusted_match = (actual_fp.lower() == tf_norm) or (
            mldsa_actual_fp is not None and mldsa_actual_fp.lower() == tf_norm
        )

    if ed_ok and mldsa_ok is True:
        if trusted_fingerprint is not None and not trusted_match:
            return VerificationResult(
                valid=False,
                tamper_evident_ok=True,
                fingerprint=actual_fp,
                trusted_fingerprint_matched=False,
                reason="Dual signature is tamper-evident against embedded keys, but fingerprint does not match trusted_fingerprint",
                signature_status=DUAL_SIGNED_LABEL,
                dual_verified=True,
                ed25519_valid=True,
                mldsa65_valid=True,
                mldsa65_fingerprint=mldsa_actual_fp,
                verified_algorithms=tuple(verified_algs),
            )
        return VerificationResult(
            valid=True,
            tamper_evident_ok=True,
            fingerprint=actual_fp,
            trusted_fingerprint_matched=trusted_match,
            reason="Verified dual-signed (Ed25519 + ML-DSA-65) over RFC 8785 JCS canonical JSON",
            signature_status=DUAL_SIGNED_LABEL,
            dual_verified=True,
            ed25519_valid=True,
            mldsa65_valid=True,
            mldsa65_fingerprint=mldsa_actual_fp,
            verified_algorithms=tuple(verified_algs),
        )

    if claims_dual or mldsa_ok is False:
        # Ed25519 verified, but ML-DSA-65 was claimed/present and missing or invalid -> single-signed, fails dual check
        return VerificationResult(
            valid=False,
            tamper_evident_ok=True,
            fingerprint=actual_fp,
            trusted_fingerprint_matched=trusted_match,
            reason=f"Dual verification failed ({mldsa_error}); only Ed25519 verified (single-signed)",
            signature_status=SINGLE_SIGNED_LABEL,
            dual_verified=False,
            ed25519_valid=True,
            mldsa65_valid=False,
            mldsa65_fingerprint=mldsa_actual_fp,
            verified_algorithms=tuple(verified_algs),
        )

    # Pre-change Ed25519-only document
    if trusted_fingerprint is not None and not trusted_match:
        return VerificationResult(
            valid=False,
            tamper_evident_ok=True,
            fingerprint=actual_fp,
            trusted_fingerprint_matched=False,
            reason="Signature is tamper-evident against embedded key, but fingerprint does not match trusted_fingerprint",
            signature_status=SINGLE_SIGNED_LABEL,
            dual_verified=False,
            ed25519_valid=True,
            mldsa65_valid=None,
            mldsa65_fingerprint=None,
            verified_algorithms=tuple(verified_algs),
        )

    return VerificationResult(
        valid=True,
        tamper_evident_ok=True,
        fingerprint=actual_fp,
        trusted_fingerprint_matched=trusted_match,
        reason="Verified Ed25519 signature over RFC 8785 JCS canonical JSON (single-signed)",
        signature_status=SINGLE_SIGNED_LABEL,
        dual_verified=False,
        ed25519_valid=True,
        mldsa65_valid=None,
        mldsa65_fingerprint=None,
        verified_algorithms=tuple(verified_algs),
    )


def sign_coverage_statement(
    payload: CoverageStatementPayload,
    keypair: SigningKeyPair,
) -> SignedCoverageStatement:
    """Sign a coverage statement payload via the shared Ed25519 + ML-DSA-65 JCS helper."""
    sig_block = sign_canonical_payload(payload.model_dump(mode="json"), keypair)
    schema_ver = "1.1.0" if sig_block.mldsa65_signature_b64 else "1.0.0"
    return SignedCoverageStatement(schema_version=schema_ver, statement=payload, signature=sig_block)


def verify_coverage_statement_dict(
    document: dict[str, Any],
    trusted_fingerprint: str | None = None,
) -> VerificationResult:
    """Verify a signed coverage statement JSON document via the shared verifier."""
    return verify_canonical_envelope(
        document, payload_key="statement", trusted_fingerprint=trusted_fingerprint
    )
