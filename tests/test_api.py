"""Pruebas de la API del core (solo en CI: en Azure la API es interna y no tiene URL pública)."""
import httpx
import pytest

from conftest import API_URL, requerida

pytestmark = pytest.mark.integracion
CUENTA = "0011000000000002"
EMBARGADA = "0011000000000013"


@pytest.fixture(scope="module")
def api():
    with httpx.Client(base_url=API_URL, headers={"x-api-key": requerida("CORE_API_KEY")}, timeout=10) as c:
        yield c


def test_health():
    assert httpx.get(f"{API_URL}/health", timeout=10).json() == {"status": "ok"}


@pytest.mark.parametrize("llave", [None, "llave-equivocada"])
def test_rechaza_sin_api_key_valida(llave):
    headers = {"x-api-key": llave} if llave else {}
    r = httpx.get(f"{API_URL}/cuentas/{CUENTA}/saldo", headers=headers, timeout=10)
    assert r.status_code in (401, 422)


def test_cliente_por_documento(api):
    r = api.get("/clientes/CC/52015838")
    assert r.status_code == 200
    assert r.json()["cliente_id"] == 1000000002


def test_cliente_inexistente(api):
    assert api.get("/clientes/CC/1").status_code == 404


def test_saldo_y_movimientos(api):
    assert api.get(f"/cuentas/{CUENTA}/saldo").status_code == 200
    movs = api.get(f"/cuentas/{CUENTA}/movimientos", params={"limite": 5}).json()
    assert 0 < len(movs) <= 5


def test_inyeccion_sql_no_rompe(api):
    r = api.get("/clientes/CC/1' OR '1'='1")
    assert r.status_code == 404


def test_pago_cuenta_embargada_rechazado(api):
    r = api.post("/pagos", json={"cuenta_origen": EMBARGADA, "tipo": "BRB", "destino": "@llave1", "valor": 1000})
    assert r.status_code == 422


def test_pago_valido_descuenta_saldo(api):
    antes = float(api.get(f"/cuentas/{CUENTA}/saldo").json()["saldo_disponible"])
    r = api.post("/pagos", json={"cuenta_origen": CUENTA, "tipo": "BRB", "destino": "@llave12345", "valor": 1000})
    assert r.status_code == 201
    despues = float(api.get(f"/cuentas/{CUENTA}/saldo").json()["saldo_disponible"])
    assert round(antes - despues, 2) == 1000


def test_valor_negativo_rechazado(api):
    r = api.post("/pagos", json={"cuenta_origen": CUENTA, "tipo": "BRB", "destino": "@x", "valor": -5})
    assert r.status_code == 422
