"""Pruebas del gateway MCP: autenticación, MFA y la regla crítica "al LLM nunca le llegan montos".
Versión automática de mcp/test_mcp.py (el código TOTP se calcula, no se escribe a mano)."""
import json
import re

import httpx
import pytest
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

from conftest import MCP_URL, requerida, totp

DOC = {"tipo_documento": "CC", "numero_documento": "52015838"}  # cliente 1000000002
PROHIBIDO = re.compile(r"saldo_disponible|saldo_contable|\"valor\"|\"deuda\"|\"cupo\"|\d{1,3}(\.\d{3})+,\d{2}|\d{5,}\.\d{2}")


# ---------------------------------------------------------------- smoke (también en Azure)
@pytest.mark.smoke
@pytest.mark.integracion
def test_health_publico():
    r = httpx.get(f"{MCP_URL}/health", timeout=15)
    assert r.status_code == 200 and r.json()["status"] == "ok"


@pytest.mark.smoke
@pytest.mark.integracion
@pytest.mark.parametrize("auth", [None, "Bearer token-falso"])
def test_mcp_exige_token(auth):
    headers = {"Authorization": auth} if auth else {}
    r = httpx.post(f"{MCP_URL}/mcp", headers=headers, json={}, timeout=15)
    assert r.status_code == 401


@pytest.mark.smoke
@pytest.mark.integracion
def test_tarjeta_inventada_da_404():
    assert httpx.get(f"{MCP_URL}/tarjetas/no-existe", timeout=15).status_code == 404


# ---------------------------------------------------------------- integración (solo CI)
async def _llamar(s, nombre, **args):
    r = await s.call_tool(nombre, args)
    texto = "\n".join(c.text for c in r.content if hasattr(c, "text"))
    try:
        return json.loads(r.content[0].text), texto
    except Exception:
        return {}, texto


@pytest.mark.integracion
async def test_flujo_mfa_y_sin_montos():
    headers = {"Authorization": f"Bearer {requerida('MCP_TOKEN')}"}
    secreto = requerida("TOTP_SECRET")
    async with streamablehttp_client(f"{MCP_URL}/mcp", headers=headers) as (read, write, _):
        async with ClientSession(read, write) as s:
            await s.initialize()
            nombres = {t.name for t in (await s.list_tools()).tools}
            assert {"verificar_codigo", "mcp_consultar_saldos_autorizados", "buscar_conocimiento"} <= nombres

            # Sin sesión: rechaza
            res, _ = await _llamar(s, "mcp_consultar_saldos_autorizados", sesion_id="inventado")
            assert "sesion_id" not in res and "tarjeta_url" not in res

            # Código equivocado: rechaza
            res, _ = await _llamar(s, "verificar_codigo", **DOC, codigo="000000" if totp(secreto) != "000000" else "111111")
            assert not res.get("sesion_id")

            # MFA correcto
            res, _ = await _llamar(s, "verificar_codigo", **DOC, codigo=totp(secreto))
            sid = res.get("sesion_id")
            assert sid, "el MFA con el código correcto debió dar sesión"

            # Consultas privadas: el LLM solo recibe un enlace, nunca montos
            for tool, extra in [("mcp_consultar_saldos_autorizados", {}),
                                ("mcp_consultar_movimientos_mes", {"cuenta": "ahorros"}),
                                ("mcp_consultar_obligaciones_propias", {})]:
                _, texto = await _llamar(s, tool, sesion_id=sid, **extra)
                assert not PROHIBIDO.search(texto), f"{tool} filtró datos financieros al LLM"

            # Cuenta ajena: rechaza
            res, _ = await _llamar(s, "mcp_consultar_movimientos_mes", sesion_id=sid, cuenta="0011000000000005")
            assert "tarjeta_url" not in res

            # Cerrar sesión invalida la sesión
            await _llamar(s, "cerrar_sesion", sesion_id=sid)
            res, _ = await _llamar(s, "mcp_consultar_obligaciones_propias", sesion_id=sid)
            assert "tarjeta_url" not in res
