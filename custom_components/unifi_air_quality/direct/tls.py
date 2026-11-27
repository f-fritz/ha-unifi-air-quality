"""Certificate for the console listener.

The sensor accepts any server certificate (it does not pin a fingerprint), so a
self-signed one is enough. Both functions block: run them in an executor.
"""

from __future__ import annotations

import datetime as dt
from pathlib import Path
import ssl

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

COMMON_NAME = "ui.com"


def generate_certificate(
    validity: dt.timedelta = dt.timedelta(days=3650),
) -> tuple[bytes, bytes]:
    """Return a new self-signed certificate and key, both PEM."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, COMMON_NAME)])
    now = dt.datetime.now(dt.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(days=1))
        .not_valid_after(now + validity)
        .add_extension(
            x509.SubjectAlternativeName([x509.DNSName(COMMON_NAME)]), critical=False
        )
        .sign(key, hashes.SHA256())
    )
    key_pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    return cert.public_bytes(serialization.Encoding.PEM), key_pem


def ensure_certificate(directory: Path) -> tuple[Path, Path]:
    """Create the certificate in ``directory`` unless it exists."""
    cert_path = directory / "console.crt"
    key_path = directory / "console.key"
    if not (cert_path.exists() and key_path.exists()):
        cert_pem, key_pem = generate_certificate()
        directory.mkdir(parents=True, exist_ok=True)
        key_path.touch(mode=0o600)
        key_path.write_bytes(key_pem)
        cert_path.write_bytes(cert_pem)
    return cert_path, key_path


def create_server_ssl_context(cert_path: Path, key_path: Path) -> ssl.SSLContext:
    """Return a server TLS context for the certificate."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert_path, key_path)
    return context
