"""
Crea un usuario del portal con contraseña y Google Authenticator.
Uso:  docker compose exec docs python crear_usuario.py <usuario> <CARGADOR|APROBADOR> "<Nombre completo>"
"""
import getpass
import os
import sys
from urllib.parse import quote

import psycopg
import segno

from seguridad import hash_password, nuevo_secreto_totp

if len(sys.argv) != 4 or sys.argv[2].upper() not in ("CARGADOR", "APROBADOR"):
    sys.exit('Uso: python crear_usuario.py <usuario> <CARGADOR|APROBADOR> "<Nombre completo>"')

usuario, rol, nombre = sys.argv[1].strip().lower(), sys.argv[2].upper(), sys.argv[3].strip()
if not usuario.replace("_", "").replace(".", "").isalnum() or len(usuario) > 40:
    sys.exit("Usuario inválido: use letras, números, punto o guion bajo (máximo 40).")

while True:
    pwd = getpass.getpass("Contraseña (mínimo 12 caracteres): ")
    if len(pwd) < 12:
        print("Muy corta, intente de nuevo.")
        continue
    if pwd != getpass.getpass("Repita la contraseña: "):
        print("No coinciden, intente de nuevo.")
        continue
    break

secreto = nuevo_secreto_totp()
with psycopg.connect(os.environ["DATABASE_URL"]) as c:
    existe = c.execute("SELECT 1 FROM kb.usuarios WHERE usuario=%s", (usuario,)).fetchone()
    if existe:
        sys.exit(f"El usuario '{usuario}' ya existe.")
    c.execute("INSERT INTO kb.usuarios (usuario, nombre, rol, pwd_hash, totp_secret) VALUES (%s,%s,%s,%s,%s)",
              (usuario, nombre, rol, hash_password(pwd), secreto))
    c.execute("INSERT INTO kb.auditoria (usuario, accion, detalle) VALUES (%s,'crear_usuario',%s)",
              ("admin-cli", f"{usuario} ({rol})"))

uri = (f"otpauth://totp/{quote('SecureBank Portal:' + usuario)}"
       f"?secret={secreto}&issuer={quote('SecureBank Portal')}&algorithm=SHA1&digits=6&period=30")
qr = segno.make(uri, error="m")
archivo = f"/app/logs/qr_portal_{usuario}.png"
qr.save(archivo, scale=8, border=4)

print(f"\nUsuario '{usuario}' creado con rol {rol}.")
print(f"\nQue {nombre} escanee este QR con Google Authenticator:\n")
qr.terminal(compact=True)
print(f"\nTambién está en  logs\\qr_portal_{usuario}.png  (bórrelo después de escanearlo).")
print(f"Clave manual: {secreto}\n")
