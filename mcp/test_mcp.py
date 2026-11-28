"""Prueba el MCP de SecureBank (Agente 1 + RAG) como lo haría un agente.
Verifica también la restricción crítica: ninguna respuesta al LLM trae montos."""
import asyncio
import json
import os
import re

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

URL = "http://localhost:8100/mcp"
HEADERS = {"Authorization": f"Bearer {os.environ['MCP_TOKEN']}"}
DOC = {"tipo_documento": "CC", "numero_documento": "52015838"}  # cliente 1000000002
PROHIBIDO = re.compile(r"saldo_disponible|saldo_contable|\"valor\"|\"deuda\"|\"cupo\"|\d{1,3}(\.\d{3})+,\d{2}|\d{5,}\.\d{2}")


async def main():
    async with streamablehttp_client(URL, headers=HEADERS) as (read, write, _):
        async with ClientSession(read, write) as s:
            await s.initialize()
            print("HERRAMIENTAS:", [t.name for t in (await s.list_tools()).tools])

            async def llamar(nombre, **args):
                r = await s.call_tool(nombre, args)
                texto = "\n".join(c.text for c in r.content if hasattr(c, "text"))
                mostrar = {k: ("***" if k == "codigo" else v) for k, v in args.items()}
                print(f"\n>>> {nombre}({mostrar})\n{texto[:400]}")
                try:
                    return json.loads(r.content[0].text), texto
                except Exception:
                    return {}, texto

            def sin_montos(texto, etiqueta):
                ok = not PROHIBIDO.search(texto)
                print(f"    [{'OK' if ok else 'FALLA'}] {etiqueta}: la respuesta al LLM {'no ' if ok else ''}contiene datos financieros")

            async def abrir(url):
                r = httpx.get(url.replace(os.environ.get("PUBLIC_BASE_URL", "http://localhost:8100"),
                                          "http://localhost:8100"), timeout=10)
                print(f"    Tarjeta {r.status_code}: {re.sub('<[^>]+>', ' ', r.text)[:160].split()!r}"[:200])
                return r.status_code

            print("\n=== 1. Consulta sin sesión (debe rechazar)")
            await llamar("mcp_consultar_saldos_autorizados", sesion_id="inventado")

            print("\n=== 2. Código equivocado (debe rechazar)")
            await llamar("verificar_codigo", **DOC, codigo="123456")

            print("\n=== 3. MFA correcto")
            codigo = input("\nEscriba el código de Google Authenticator (SecureBank): ").strip()
            res, _ = await llamar("verificar_codigo", **DOC, codigo=codigo)
            sid = res.get("sesion_id")
            if not sid:
                print("No se obtuvo sesión; revise el código y repita.")
                return

            print("\n=== 4. Saldos: el LLM solo recibe el enlace")
            res, txt = await llamar("mcp_consultar_saldos_autorizados", sesion_id=sid)
            sin_montos(txt, "saldos")
            if res.get("tarjeta_url"):
                await abrir(res["tarjeta_url"])

            print("\n=== 5. Movimientos del mes de la cuenta de ahorros")
            res, txt = await llamar("mcp_consultar_movimientos_mes", sesion_id=sid, cuenta="ahorros")
            sin_montos(txt, "movimientos")

            print("\n=== 6. Obligaciones propias")
            res, txt = await llamar("mcp_consultar_obligaciones_propias", sesion_id=sid)
            sin_montos(txt, "obligaciones")

            print("\n=== 7. Cuenta ajena (debe rechazar)")
            await llamar("mcp_consultar_movimientos_mes", sesion_id=sid, cuenta="0011000000000005")

            print("\n=== 8. Tarjeta reutilizada más de 3 veces (la 4a debe dar 404)")
            res, _ = await llamar("mcp_consultar_saldos_autorizados", sesion_id=sid)
            for _ in range(4):
                await abrir(res["tarjeta_url"])

            print("\n=== 9. Cerrar sesión y volver a consultar (debe rechazar)")
            await llamar("cerrar_sesion", sesion_id=sid)
            await llamar("mcp_consultar_obligaciones_propias", sesion_id=sid)

            print("\n=== 10. RAG: pregunta pública (sin MFA)")
            await llamar("buscar_conocimiento", pregunta="¿Qué productos de ahorro tienen para pensionados?")


asyncio.run(main())
