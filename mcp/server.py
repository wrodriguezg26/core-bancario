"""
SecureBank - Servidor MCP + Tool Gateway (solo consulta)

Corre dos agentes sobre el mismo servidor:
  1. Agente 1 - Consultas Bancarias Privadas (toolkit securebank_core):
       verificar_codigo, mcp_consultar_saldos_autorizados, mcp_consultar_movimientos_mes,
       mcp_consultar_obligaciones_propias, cerrar_sesion.
  2. Agente de información pública con RAG (toolkit securebank_publico):
       buscar_conocimiento (semántico con embeddings + Chroma; respaldo por texto completo).

Restricción crítica (SecureBank v5.0): los resultados financieros NUNCA se devuelven al LLM.
Las herramientas del Agente 1 devuelven solo un enlace opaco a una tarjeta que construye y
presenta el Backend (tarjetas.py). El LLM interpreta la intención; no es autoridad de autorización.

Controles del gateway:
  - Solo herramientas de lectura (no se expone POST /pagos).
  - Autenticación del cliente MCP (Orchestrate) con token Bearer.
  - MFA TOTP (Google Authenticator), anti-replay, bloqueo tras 3 fallos, error genérico.
  - Sesión de 15 min: el cliente_id lo resuelve el gateway desde la sesión, nunca el agente.
  - Pertenencia: solo cuentas asociadas a la identidad de la sesión.
  - Validación de parámetros y lista blanca de campos en las respuestas del core.
  - Auditoría de cada llamada (sin documentos, montos ni códigos).
"""
import base64
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import struct
import time
import asyncio
import calendar
from typing import Optional

import httpx
import uvicorn
from mcp.server.fastmcp import FastMCP

import rag
import tarjetas

CORE_API_URL = os.environ.get("CORE_API_URL", "http://api:8000")
CORE_API_KEY = os.environ["CORE_API_KEY"]
DOCS_URL = os.environ.get("DOCS_URL", "http://docs:8200")
DOCS_API_KEY = os.environ.get("DOCS_API_KEY", "")
MCP_TOKEN = os.environ["MCP_TOKEN"]
MAX_FILAS = 50
PUBLIC_BASE_URL = os.environ.get("PUBLIC_BASE_URL", "http://localhost:8100").rstrip("/")
MES_VIGENTE = os.environ.get("MES_VIGENTE", "").strip()   # "AAAA-MM" solo para la demo; vacío = mes actual
TIPOS_DEPOSITO = {"AH", "CC"}
TIPOS_OBLIGACION = {"TC", "CR"}

TOTP_SECRET = os.environ.get("TOTP_SECRET", "").replace(" ", "").upper()
if len(TOTP_SECRET) < 16:
    # Sin secreto (o muy corto) cualquiera podría calcular los códigos: no arrancar
    raise SystemExit("TOTP_SECRET no configurado o demasiado corto")
MAX_INTENTOS = 3               # intentos fallidos antes de bloquear
BLOQUEO = 15 * 60              # segundos de bloqueo
SESION_VIGENCIA = 15 * 60      # duración de la sesión verificada

LOG_DIR = "/app/logs"
os.makedirs(LOG_DIR, exist_ok=True)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
audit = logging.getLogger("audit")
_fh = logging.FileHandler(f"{LOG_DIR}/auditoria.log", encoding="utf-8")
_fh.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
audit.addHandler(_fh)

RE_CUENTA = re.compile(r"^\d{16}$")
RE_DOC = re.compile(r"^\d{5,15}$")
RE_OTP = re.compile(r"^\d{6}$")
RE_CUENTA_REF = re.compile(r"^(\d{4}|\d{16})$")
RE_MES = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
TIPOS_DOC = {"CC", "CE", "NI", "PA"}

# Estado en memoria (se pierde al reiniciar el contenedor: todas las sesiones caducan)
fallos: dict[str, int] = {}       # clave documento -> intentos fallidos
bloqueos: dict[str, float] = {}   # clave documento -> bloqueado hasta
ultimo_paso: dict[str, int] = {}  # clave documento -> último paso TOTP usado (anti-replay)
sesiones: dict[str, dict] = {}    # sesion_id -> {cliente_id, expira}

mcp = FastMCP("securebank-core", host="0.0.0.0", port=8100)


# ------------------------------------------------------------------ helpers
class GatewayError(Exception):
    pass


async def core_get(path: str, params: Optional[dict] = None):
    async with httpx.AsyncClient(base_url=CORE_API_URL, timeout=10) as c:
        r = await c.get(path, params=params, headers={"x-api-key": CORE_API_KEY})
    if r.status_code == 404:
        raise GatewayError("No encontrado")
    if r.status_code >= 400:
        raise GatewayError("El core bancario no pudo atender la consulta")
    return r.json()


def log(tool: str, **campos):
    audit.info(json.dumps({"tool": tool, **campos}, ensure_ascii=False))


def totp(secret_b32: str, paso: int) -> str:
    """RFC 6238: HMAC-SHA1, 6 dígitos, pasos de 30 segundos (lo que usa Google Authenticator)."""
    key = base64.b32decode(secret_b32 + "=" * (-len(secret_b32) % 8))
    h = hmac.new(key, struct.pack(">Q", paso), hashlib.sha1).digest()
    o = h[-1] & 0x0F
    return f"{(struct.unpack('>I', h[o:o + 4])[0] & 0x7FFFFFFF) % 1_000_000:06d}"


def paso_valido(codigo: str, ahora: float) -> Optional[int]:
    """Devuelve el paso TOTP que coincide (tolerancia ±30 s), o None."""
    actual = int(ahora // 30)
    for paso in (actual, actual - 1, actual + 1):
        if hmac.compare_digest(totp(TOTP_SECRET, paso), codigo):
            return paso
    return None


def doc_valido(tipo: str, numero: str) -> tuple[str, str]:
    td = (tipo or "").upper().strip()
    nd = (numero or "").strip()
    if td not in TIPOS_DOC or not RE_DOC.match(nd):
        raise GatewayError("Documento inválido")
    return td, nd


def sesion_cliente(sesion_id: str) -> int:
    """Devuelve el cliente_id de una sesión verificada con MFA, o rechaza."""
    s = sesiones.get(sesion_id or "")
    if not s or s["expira"] < time.time():
        sesiones.pop(sesion_id or "", None)
        raise GatewayError("Sesión no válida o vencida. Inicie la autenticación MFA de nuevo.")
    return s["cliente_id"]


async def productos_propios(cliente_id: int, tipos: set) -> list:
    """Productos del cliente de la sesión, filtrados por tipo, con lista blanca de campos."""
    productos = await core_get(f"/clientes/{cliente_id}/productos")
    campos = ("numero", "producto", "tipo", "estado", "saldo_disponible", "saldo_contable", "cupo", "deuda")
    salida = []
    for p in productos:
        if not isinstance(p, dict) or p.get("tipo") not in tipos:
            continue
        if not re.fullmatch(r"\d{16}", str(p.get("numero", ""))):
            raise GatewayError("Respuesta del core inválida")
        salida.append({k: p.get(k) for k in campos})
    return salida


async def resolver_cuenta(cliente_id: int, cuenta: str) -> str:
    """Identifica una cuenta PROPIA de depósito por: número completo (16 dígitos),
    últimos 4 dígitos, o tipo ("ahorros" / "corriente")."""
    ref = (cuenta or "").strip().lower().replace(" ", "")
    propias = await productos_propios(cliente_id, TIPOS_DEPOSITO)
    if ref in ("ahorros", "ahorro", "cuentadeahorros"):
        coinciden = [p["numero"] for p in propias if p["tipo"] == "AH"]
    elif ref in ("corriente", "cuentacorriente"):
        coinciden = [p["numero"] for p in propias if p["tipo"] == "CC"]
    elif RE_CUENTA_REF.match(ref):
        coinciden = [p["numero"] for p in propias if p["numero"] == ref or (len(ref) == 4 and p["numero"].endswith(ref))]
    else:
        raise GatewayError('Indique la cuenta como "ahorros", "corriente", los últimos 4 dígitos o el número completo')
    if not coinciden:
        raise GatewayError("La cuenta no pertenece al cliente")   # no revela si existe
    if len(coinciden) > 1:
        raise GatewayError('Hay varias cuentas que coinciden: indique "ahorros", "corriente" o el número completo')
    return coinciden[0]


def mes_vigente() -> tuple[str, str, str]:
    mes = MES_VIGENTE if RE_MES.match(MES_VIGENTE) else time.strftime("%Y-%m")
    anio, m = int(mes[:4]), int(mes[5:])
    return mes, f"{mes}-01", f"{mes}-{calendar.monthrange(anio, m)[1]:02d}"


def respuesta_tarjeta(tipo: str, cliente_id: int, datos: dict) -> dict:
    """Lo único que ve el LLM: un enlace opaco, sin montos ni datos financieros."""
    token = tarjetas.crear(tipo, cliente_id, datos)
    return {"estado": "listo", "tarjeta_url": f"{PUBLIC_BASE_URL}/tarjetas/{token}",
            "vigencia_minutos": tarjetas.VIGENCIA_SEG // 60,
            "instruccion": "Entregue este enlace al cliente. Los resultados solo se muestran en la tarjeta."}


async def ejecutar(tool: str, fn, **campos_log):
    """Auditoría + traducción de errores a mensajes seguros."""
    try:
        res = await fn()
        log(tool, resultado="ok", **campos_log)
        return res
    except GatewayError as e:
        log(tool, resultado="rechazado", motivo=str(e), **campos_log)
        return {"error": str(e)}
    except Exception:
        logging.exception("Error en %s", tool)
        log(tool, resultado="error", **campos_log)
        return {"error": "Error interno del gateway"}


# ------------------------------------------------------------------ MFA
@mcp.tool()
async def verificar_codigo(tipo_documento: str, numero_documento: str, codigo: str):
    """MFA del cliente. Verifica el código de 6 dígitos que el cliente ve en su app
    Google Authenticator (cuenta "SecureBank"). tipo_documento: CC, CE, NI o PA.
    Si es correcto devuelve un sesion_id (válido 15 minutos) que se usa en todas las consultas.
    Sin sesion_id no se puede consultar ningún dato."""
    async def run():
        if not TOTP_SECRET:
            raise GatewayError("MFA no configurado en el gateway")
        td, nd = doc_valido(tipo_documento, numero_documento)
        clave = f"{td}:{nd}"
        ahora = time.time()
        if bloqueos.get(clave, 0) > ahora:
            raise GatewayError("Demasiados intentos fallidos. Intente de nuevo en 15 minutos.")

        def fallo(msg="Código incorrecto o documento no válido."):
            fallos[clave] = fallos.get(clave, 0) + 1
            if fallos[clave] >= MAX_INTENTOS:
                fallos.pop(clave, None)
                bloqueos[clave] = ahora + BLOQUEO
                return GatewayError("Código incorrecto. Se agotaron los intentos: "
                                    "autenticación bloqueada por 15 minutos.")
            return GatewayError(f"{msg} Intentos restantes: {MAX_INTENTOS - fallos[clave]}.")

        cod = (codigo or "").strip().replace(" ", "")
        paso = paso_valido(cod, ahora) if RE_OTP.match(cod) else None
        if paso is None:
            raise fallo()
        if paso <= ultimo_paso.get(clave, -1):
            raise fallo("Ese código ya fue usado. Espere el siguiente código de la app.")
        try:
            c = await core_get(f"/clientes/{td}/{nd}")
        except GatewayError:
            c = None
        if not c or c["estado"] != "A":
            raise fallo()  # mismo mensaje: no revela si el documento existe

        ultimo_paso[clave] = paso
        fallos.pop(clave, None)
        sesion_id = secrets.token_urlsafe(24)
        sesiones[sesion_id] = {"cliente_id": c["cliente_id"], "expira": ahora + SESION_VIGENCIA}
        return {"autenticado": True, "sesion_id": sesion_id,
                "cliente": f"{c['nombres']} {c['apellidos']}",
                "vigencia_minutos": SESION_VIGENCIA // 60}
    return await ejecutar("verificar_codigo", run, tipo_documento=tipo_documento)


@mcp.tool()
async def cerrar_sesion(sesion_id: str):
    """Cierra la sesión autenticada del cliente."""
    async def run():
        sesiones.pop(sesion_id or "", None)
        return {"mensaje": "Sesión cerrada"}
    return await ejecutar("cerrar_sesion", run)


# ------------------------------------------------------------------ Agente 1: consultas privadas (requieren sesión MFA)
@mcp.tool()
async def mcp_consultar_saldos_autorizados(sesion_id: str):
    """Consulta los saldos consolidados de las cuentas de depósito (ahorros y corriente)
    pertenecientes al cliente autenticado. Requiere sesion_id de verificar_codigo.
    No devuelve montos: devuelve tarjeta_url, una tarjeta que el cliente abre para ver sus saldos."""
    async def run():
        cid = sesion_cliente(sesion_id)
        cuentas = await productos_propios(cid, TIPOS_DEPOSITO)
        return respuesta_tarjeta("saldos", cid, {"cuentas": cuentas})
    return await ejecutar("mcp_consultar_saldos_autorizados", run)


@mcp.tool()
async def mcp_consultar_movimientos_mes(sesion_id: str, cuenta: str):
    """Consulta los movimientos del mes en curso de UNA cuenta específica del cliente autenticado.
    cuenta: "ahorros", "corriente", los últimos 4 dígitos o los 16 dígitos de una cuenta propia.
    Requiere sesion_id.
    No devuelve movimientos: devuelve tarjeta_url, una tarjeta que el cliente abre para verlos."""
    async def run():
        cid = sesion_cliente(sesion_id)
        numero = await resolver_cuenta(cid, cuenta)
        mes, desde, hasta = mes_vigente()
        movs = await core_get(f"/cuentas/{numero}/movimientos",
                              {"desde": desde, "hasta": hasta, "limite": 200})
        campos = ("fecha", "descripcion", "canal", "tipo", "valor", "saldo_posterior")
        movs = [{k: m.get(k) for k in campos} for m in movs if isinstance(m, dict)
                and desde <= str(m.get("fecha", "")) <= hasta]
        return respuesta_tarjeta("movimientos", cid, {"cuenta": numero, "mes": mes, "movimientos": movs})
    return await ejecutar("mcp_consultar_movimientos_mes", run)


@mcp.tool()
async def mcp_consultar_obligaciones_propias(sesion_id: str):
    """Consulta los saldos de tarjetas de crédito y préstamos personales del cliente autenticado.
    Requiere sesion_id. No devuelve montos: devuelve tarjeta_url para que el cliente los vea."""
    async def run():
        cid = sesion_cliente(sesion_id)
        obligaciones = [dict(o, fecha_limite_pago="Pendiente de definición (el core no la expone)")
                        for o in await productos_propios(cid, TIPOS_OBLIGACION)]
        return respuesta_tarjeta("obligaciones", cid, {"obligaciones": obligaciones})
    return await ejecutar("mcp_consultar_obligaciones_propias", run)


# ------------------------------------------------------------------ Agente de información pública (RAG)
async def buscar_texto_completo(q: str) -> list:
    async with httpx.AsyncClient(base_url=DOCS_URL, timeout=10) as c:
        r = await c.get("/api/buscar", params={"q": q, "limite": 5}, headers={"x-api-key": DOCS_API_KEY})
    if r.status_code >= 400:
        raise GatewayError("La base de conocimiento no pudo atender la consulta")
    return r.json()


@mcp.tool()
async def buscar_conocimiento(pregunta: str):
    """Busca en la base de conocimiento PÚBLICA de SecureBank (productos, tarifas, tasas,
    requisitos, canales, seguridad, Bre-B). Solo contiene documentos aprobados por el proceso
    de cuatro ojos. No requiere MFA y no contiene datos de clientes.
    Devuelve fragmentos con el documento, la versión y la fecha de aprobación."""
    async def run():
        q = (pregunta or "").strip()
        if not q or len(q) > 300:
            raise GatewayError("La pregunta debe tener entre 1 y 300 caracteres")
        if not DOCS_API_KEY:
            raise GatewayError("Base de conocimiento no configurada")
        motor, resultados = "semantico", []
        try:
            resultados = await asyncio.to_thread(rag.buscar, q)
        except Exception:
            logging.exception("Búsqueda semántica fallida; se usa texto completo")
        if not resultados:
            motor, resultados = "texto_completo", await buscar_texto_completo(q)
        if not resultados:
            return {"resultados": [], "mensaje": "No hay información aprobada sobre ese tema."}
        return {"motor": motor, "resultados": resultados}
    return await ejecutar("buscar_conocimiento", run)


# ------------------------------------------------------------------ auth + arranque
async def responder(send, status: int, cuerpo: bytes, tipo: bytes):
    await send({"type": "http.response.start", "status": status,
                "headers": [(b"content-type", tipo), (b"cache-control", b"no-store"),
                            (b"x-content-type-options", b"nosniff"), (b"referrer-policy", b"no-referrer"),
                            (b"content-security-policy", b"default-src 'none'; style-src 'unsafe-inline'")]})
    await send({"type": "http.response.body", "body": cuerpo})


class BearerAuth:
    """Middleware ASGI: exige 'Authorization: Bearer <MCP_TOKEN>' salvo en /health y /tarjetas/<token>."""

    def __init__(self, app, token: str):
        self.app = app
        self.esperado = f"Bearer {token}".encode()

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["path"] == "/health":
            cuerpo = json.dumps({"status": "ok", "rag": rag.estado}).encode()
            return await responder(send, 200, cuerpo, b"application/json")
        if scope["type"] == "http" and scope["path"].startswith("/tarjetas/") and scope["method"] == "GET":
            t = tarjetas.consumir(scope["path"][len("/tarjetas/"):])
            log("tarjeta_vista", resultado="ok" if t else "rechazado")
            html_ = tarjetas.render(t) if t else tarjetas.pagina_vencida()
            return await responder(send, 200 if t else 404, html_.encode(), b"text/html; charset=utf-8")
        if scope["type"] == "http":
            auth = dict(scope["headers"]).get(b"authorization", b"")
            if not hmac.compare_digest(auth, self.esperado):
                return await responder(send, 401, b'{"error":"no autorizado"}', b"application/json")
        await self.app(scope, receive, send)


if __name__ == "__main__":
    rag.iniciar()   # sincroniza el índice semántico con los documentos aprobados del portal
    app = BearerAuth(mcp.streamable_http_app(), MCP_TOKEN)  # endpoint MCP en /mcp
    uvicorn.run(app, host="0.0.0.0", port=8100)
