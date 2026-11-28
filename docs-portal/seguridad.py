"""Contraseñas (PBKDF2) y TOTP (RFC 6238) sin dependencias externas."""
import base64
import hashlib
import hmac
import secrets
import struct
import time
from typing import Optional

ITERACIONES = 240_000


def hash_password(password: str) -> str:
    sal = secrets.token_bytes(16)
    h = hashlib.pbkdf2_hmac("sha256", password.encode(), sal, ITERACIONES)
    return f"pbkdf2_sha256${ITERACIONES}${sal.hex()}${h.hex()}"


def verificar_password(password: str, almacenado: str) -> bool:
    try:
        _, it, sal, h = almacenado.split("$")
        calc = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(sal), int(it))
        return hmac.compare_digest(calc.hex(), h)
    except Exception:
        return False


def nuevo_secreto_totp() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")


def totp(secret_b32: str, paso: int) -> str:
    key = base64.b32decode(secret_b32 + "=" * (-len(secret_b32) % 8))
    h = hmac.new(key, struct.pack(">Q", paso), hashlib.sha1).digest()
    o = h[-1] & 0x0F
    return f"{(struct.unpack('>I', h[o:o + 4])[0] & 0x7FFFFFFF) % 1_000_000:06d}"


def paso_totp_valido(secret_b32: str, codigo: str, ahora: Optional[float] = None) -> Optional[int]:
    """Paso TOTP que coincide con el código (tolerancia ±30 s), o None."""
    codigo = (codigo or "").strip().replace(" ", "")
    if len(codigo) != 6 or not codigo.isdigit():
        return None
    actual = int((ahora or time.time()) // 30)
    for paso in (actual, actual - 1, actual + 1):
        if hmac.compare_digest(totp(secret_b32, paso), codigo):
            return paso
    return None
