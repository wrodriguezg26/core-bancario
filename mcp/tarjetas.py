"""
Tarjetas de resultados financieros (lado Backend).

Restricción crítica de SecureBank v5.0: los saldos, movimientos y resultados financieros
NUNCA se envían al LLM ni quedan en el historial de la conversación. Las herramientas MCP
solo devuelven al agente un enlace opaco a una tarjeta; el Backend construye y presenta
la tarjeta directamente al cliente.

- Token aleatorio de 256 bits, válido 5 minutos y máximo 3 vistas.
- Los datos viven solo en memoria del Backend; al vencer se borran.
- Números de cuenta enmascarados (últimos 4 dígitos).
"""
import html
import secrets
import threading
import time

VIGENCIA_SEG = 5 * 60
MAX_VISTAS = 3

_tarjetas: dict[str, dict] = {}
_lock = threading.Lock()
E = html.escape

ESTADOS_CUENTA = {"A": "Activa", "I": "Inactiva", "E": "Embargada", "C": "Cancelada"}


def enmascarar(numero: str) -> str:
    return "•••• " + str(numero)[-4:]


def pesos(v) -> str:
    try:
        return "$" + f"{float(v):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    except (TypeError, ValueError):
        return "—"


def crear(tipo: str, cliente_id: int, datos: dict) -> str:
    token = secrets.token_urlsafe(32)
    with _lock:
        ahora = time.time()
        for t in [t for t, v in _tarjetas.items() if v["expira"] < ahora]:
            _tarjetas.pop(t, None)
        _tarjetas[token] = {"tipo": tipo, "cliente_id": cliente_id, "datos": datos,
                            "expira": ahora + VIGENCIA_SEG, "vistas": 0}
    return token


def consumir(token: str):
    """Devuelve la tarjeta si es válida y cuenta una vista; None si no existe o venció."""
    with _lock:
        t = _tarjetas.get(token or "")
        if not t:
            return None
        if t["expira"] < time.time() or t["vistas"] >= MAX_VISTAS:
            _tarjetas.pop(token, None)
            return None
        t["vistas"] += 1
        return dict(t)


# ------------------------------------------------------------------ HTML
CSS = """body{font-family:system-ui,Segoe UI,Arial,sans-serif;background:#eef1f5;margin:0;color:#1d2433}
.card{max-width:720px;margin:32px auto;background:#fff;border-radius:14px;box-shadow:0 2px 10px #0001;overflow:hidden}
.top{background:#0b3d6e;color:#fff;padding:18px 24px}.top small{opacity:.8}
.body{padding:20px 24px}table{width:100%;border-collapse:collapse;font-size:14px}
th,td{text-align:left;padding:8px;border-bottom:1px solid #e5e7eb}td.n{text-align:right;font-variant-numeric:tabular-nums}
.pie{padding:12px 24px;background:#f9fafb;font-size:12px;color:#667085}.c{color:#05603a}.d{color:#b42318}"""


def _pagina(titulo: str, cuerpo: str, vistas: int, expira: float) -> str:
    restante = max(0, int((expira - time.time()) // 60))
    return (f"<!doctype html><html lang='es'><head><meta charset='utf-8'>"
            f"<meta name='robots' content='noindex'><title>{E(titulo)} · SecureBank</title>"
            f"<style>{CSS}</style></head><body><div class='card'>"
            f"<div class='top'><b>SecureBank</b><br><small>{E(titulo)}</small></div>"
            f"<div class='body'>{cuerpo}</div>"
            f"<div class='pie'>Tarjeta generada por el Backend de SecureBank. Estos datos no se comparten con el "
            f"asistente. Vence en {restante} min · vista {vistas} de {MAX_VISTAS}.</div></div></body></html>")


def render(t: dict) -> str:
    d, tipo = t["datos"], t["tipo"]
    if tipo == "saldos":
        filas = "".join(
            f"<tr><td>{E(p['producto'])}</td><td>{enmascarar(p['numero'])}</td>"
            f"<td>{E(ESTADOS_CUENTA.get(p['estado'], p['estado']))}</td>"
            f"<td class='n'>{pesos(p['saldo_disponible'])}</td><td class='n'>{pesos(p['saldo_contable'])}</td></tr>"
            for p in d["cuentas"]) or "<tr><td colspan='5'>No tiene cuentas de depósito.</td></tr>"
        cuerpo = ("<h3>Saldos de sus cuentas</h3><table><tr><th>Producto</th><th>Cuenta</th><th>Estado</th>"
                  f"<th>Disponible</th><th>Contable</th></tr>{filas}</table>")
        return _pagina("Saldos autorizados", cuerpo, t["vistas"], t["expira"])
    if tipo == "movimientos":
        filas = "".join(
            f"<tr><td>{E(m['fecha'])}</td><td>{E(m['descripcion'])}</td><td>{E(m['canal'])}</td>"
            f"<td class='n {'c' if m['tipo'] == 'C' else 'd'}'>{'+' if m['tipo'] == 'C' else '−'}{pesos(m['valor'])}</td>"
            f"<td class='n'>{pesos(m['saldo_posterior'])}</td></tr>"
            for m in d["movimientos"]) or "<tr><td colspan='5'>Sin movimientos en el mes vigente.</td></tr>"
        cuerpo = (f"<h3>Movimientos de {E(d['mes'])} · cuenta {enmascarar(d['cuenta'])}</h3>"
                  "<table><tr><th>Fecha</th><th>Descripción</th><th>Canal</th><th>Valor</th><th>Saldo</th></tr>"
                  f"{filas}</table>")
        return _pagina("Movimientos del mes vigente", cuerpo, t["vistas"], t["expira"])
    if tipo == "obligaciones":
        filas = "".join(
            f"<tr><td>{E(o['producto'])}</td><td>{enmascarar(o['numero'])}</td>"
            f"<td class='n'>{pesos(o['cupo'])}</td><td class='n'>{pesos(o['deuda'])}</td>"
            f"<td>{E(o['fecha_limite_pago'])}</td></tr>"
            for o in d["obligaciones"]) or "<tr><td colspan='5'>No tiene obligaciones financieras.</td></tr>"
        cuerpo = ("<h3>Sus obligaciones financieras</h3><table><tr><th>Producto</th><th>Número</th><th>Cupo / monto</th>"
                  f"<th>Saldo adeudado</th><th>Fecha límite de pago</th></tr>{filas}</table>")
        return _pagina("Obligaciones propias", cuerpo, t["vistas"], t["expira"])
    return _pagina("Tarjeta", "<p>Tipo de tarjeta no soportado.</p>", t["vistas"], t["expira"])


def pagina_vencida() -> str:
    return _pagina("Tarjeta no disponible",
                   "<p>Esta tarjeta no existe, ya venció o superó el número de vistas permitido. "
                   "Pida la consulta de nuevo al asistente.</p>", 0, time.time())
