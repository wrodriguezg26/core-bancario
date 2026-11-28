"""
Enrolamiento TOTP: genera el secreto y el QR para Google Authenticator.
Uso: docker compose exec mcp python enrolar.py
"""
import base64
import secrets
from urllib.parse import quote

import segno

secreto = base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")
uri = (f"otpauth://totp/{quote('SecureBank:Clientes demo')}"
       f"?secret={secreto}&issuer=SecureBank&algorithm=SHA1&digits=6&period=30")

qr = segno.make(uri, error="m")
qr.save("/app/logs/totp_qr.png", scale=8, border=4)

print("\n1) Escanee este QR con Google Authenticator (+ > Escanear un código QR):\n")
qr.terminal(compact=True)
print("\n   Si no se ve bien, abra el archivo  logs\\totp_qr.png  y escanéelo desde ahí.")
print("   O agréguelo a mano (+ > Ingresar clave de configuración):")
print(f"      Cuenta: SecureBank   Clave: {secreto}   Tipo: Basado en tiempo")
print("\n2) Agregue esta línea al archivo .env y reinicie el MCP:\n")
print(f"   TOTP_SECRET={secreto}\n")
