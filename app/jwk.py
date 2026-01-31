from __future__ import annotations

import base64
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

DATA_DIR = Path("data")
DATA_DIR.mkdir(parents=True, exist_ok=True)

PRIV_PATH = DATA_DIR / "jwt_private.pem"
PUB_PATH = DATA_DIR / "jwt_public.pem"
KID_PATH = DATA_DIR / "jwt_kid.txt"


def _b64url_uint(n: int) -> str:
    b = n.to_bytes((n.bit_length() + 7) // 8, "big")
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode("ascii")


@dataclass
class KeyMaterial:
    kid: str
    private_pem: bytes
    public_pem: bytes
    jwks: dict[str, Any]


def load_or_create_rsa_keypair() -> KeyMaterial:
    # Persist keys so tokens remain valid across restarts.
    if PRIV_PATH.exists() and PUB_PATH.exists() and KID_PATH.exists():
        kid = KID_PATH.read_text().strip()
        private_pem = PRIV_PATH.read_bytes()
        public_pem = PUB_PATH.read_bytes()
        jwks = _build_jwks(public_pem, kid)
        return KeyMaterial(kid=kid, private_pem=private_pem, public_pem=public_pem, jwks=jwks)

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private_pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    public_pem = key.public_key().public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    )

    kid = base64.urlsafe_b64encode(os.urandom(12)).rstrip(b"=").decode("ascii")
    PRIV_PATH.write_bytes(private_pem)
    PUB_PATH.write_bytes(public_pem)
    KID_PATH.write_text(kid)

    jwks = _build_jwks(public_pem, kid)
    return KeyMaterial(kid=kid, private_pem=private_pem, public_pem=public_pem, jwks=jwks)


def _build_jwks(public_pem: bytes, kid: str) -> dict[str, Any]:
    pub = serialization.load_pem_public_key(public_pem)
    if not isinstance(pub, rsa.RSAPublicKey):
        raise RuntimeError("Expected RSA public key")

    numbers = pub.public_numbers()
    jwk = {
        "kty": "RSA",
        "kid": kid,
        "use": "sig",
        "alg": "RS256",
        "n": _b64url_uint(numbers.n),
        "e": _b64url_uint(numbers.e),
    }
    return {"keys": [jwk]}
