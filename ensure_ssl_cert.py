"""Generate and refresh a local self-signed TLS certificate for LAN HTTPS /scan access."""

from __future__ import annotations

import ipaddress
import json
import socket
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from storage import DATA_DIR, load_json, save_json

CERTS_DIR = DATA_DIR / "certs"
CERT_PATH = CERTS_DIR / "cert.pem"
KEY_PATH = CERTS_DIR / "key.pem"
META_PATH = CERTS_DIR / "cert_meta.json"


def get_lan_ip() -> str:
    """Detect the active LAN IPv4 address using a non-sending UDP socket."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("8.8.8.8", 80))
        ip = sock.getsockname()[0]
        if ip and not ip.startswith("127."):
            return ip
    except OSError:
        pass
    finally:
        sock.close()
    return "127.0.0.1"


def _needs_regen(lan_ip: str, hostname: str) -> bool:
    if not CERT_PATH.exists() or not KEY_PATH.exists() or not META_PATH.exists():
        return True
    meta = load_json(META_PATH, {})
    if not isinstance(meta, dict):
        return True
    if meta.get("lan_ip") != lan_ip or meta.get("hostname") != hostname:
        return True
    expires_raw = meta.get("expires_at")
    if not expires_raw:
        return True
    try:
        expires_dt = datetime.fromisoformat(str(expires_raw))
        if expires_dt - datetime.now(timezone.utc) < timedelta(days=30):
            return True
    except ValueError:
        return True
    return False


def ensure_local_cert() -> dict[str, Any]:
    """Ensure data/certs/cert.pem and key.pem exist and include the current LAN IP."""
    CERTS_DIR.mkdir(parents=True, exist_ok=True)
    lan_ip = get_lan_ip()
    hostname = socket.gethostname() or "localhost"

    if not _needs_regen(lan_ip, hostname):
        return {
            "lan_ip": lan_ip,
            "hostname": hostname,
            "cert_path": str(CERT_PATH),
            "key_path": str(KEY_PATH),
            "regenerated": False,
        }

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now = datetime.now(timezone.utc)
    expires_at = now + timedelta(days=825)

    subject = issuer = x509.Name(
        [
            x509.NameAttribute(NameOID.COMMON_NAME, "Movie Shelf Local Admin"),
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Movie Shelf"),
        ]
    )

    dns_names = ["localhost", hostname]
    if "." not in hostname:
        dns_names.append(f"{hostname}.local")

    san_entries: list[x509.GeneralName] = [x509.DNSName(name) for name in dict.fromkeys(dns_names)]
    ip_list = ["127.0.0.1"]
    if lan_ip not in ip_list:
        ip_list.append(lan_ip)
    for ip_str in ip_list:
        san_entries.append(x509.IPAddress(ipaddress.ip_address(ip_str)))

    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(expires_at)
        .add_extension(x509.SubjectAlternativeName(san_entries), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]),
            critical=False,
        )
        .sign(key, hashes.SHA256())
    )

    KEY_PATH.write_bytes(
        key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.TraditionalOpenSSL,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )
    CERT_PATH.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    save_json(
        META_PATH,
        {
            "lan_ip": lan_ip,
            "hostname": hostname,
            "san_ips": ip_list,
            "san_dns": list(dict.fromkeys(dns_names)),
            "expires_at": expires_at.replace(microsecond=0).isoformat(),
        },
    )

    return {
        "lan_ip": lan_ip,
        "hostname": hostname,
        "cert_path": str(CERT_PATH),
        "key_path": str(KEY_PATH),
        "regenerated": True,
    }


if __name__ == "__main__":
    info = ensure_local_cert()
    print(info["lan_ip"])
