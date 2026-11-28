"""Configuración común. Las URLs y llaves salen de variables de entorno, así las mismas
pruebas corren contra docker compose (CI) o contra Azure (smoke test después del despliegue)."""
import base64
import hashlib
import hmac
import os
import struct
import time

import pytest

API_URL = os.environ.get("API_URL", "http://localhost:8000")
MCP_URL = os.environ.get("MCP_URL", "http://localhost:8100")
DOCS_URL = os.environ.get("DOCS_URL", "http://localhost:8200")


def totp(secret_b32: str, paso: int | None = None) -> str:
    """Mismo algoritmo RFC 6238 del gateway: así el CI hace el MFA sin un celular."""
    paso = int(time.time() // 30) if paso is None else paso
    key = base64.b32decode(secret_b32 + "=" * (-len(secret_b32) % 8))
    h = hmac.new(key, struct.pack(">Q", paso), hashlib.sha1).digest()
    o = h[-1] & 0x0F
    return f"{(struct.unpack('>I', h[o:o + 4])[0] & 0x7FFFFFFF) % 1_000_000:06d}"


def requerida(nombre: str) -> str:
    valor = os.environ.get(nombre)
    if not valor:
        pytest.skip(f"Falta la variable {nombre}")
    return valor
