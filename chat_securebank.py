"""
Chat por consola con el agente securebank_consultas de watsonx Orchestrate.

Usa la sesión del ADK (orchestrate env activate securebank) para autenticarse
y la API /v1/orchestrate/{agent_id}/chat/completions. El hilo de conversación
se mantiene con el header X-IBM-THREAD-ID, así el agente recuerda la sesión MFA.

Uso (desde Ubuntu con el entorno wxo activo):  python3 chat_securebank.py
"""
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

import yaml  # viene instalado con el ADK

ENV = os.environ.get("WXO_ENV", "securebank")
AGENTE = os.environ.get("WXO_AGENT", "securebank_consultas")


def buscar(d, claves):
    """Busca recursivamente la primera clave que exista en un dict anidado."""
    if isinstance(d, dict):
        for k in claves:
            if d.get(k):
                return d[k]
        for v in d.values():
            r = buscar(v, claves)
            if r:
                return r
    return None


def config_adk():
    url = os.environ.get("WXO_URL")
    token = os.environ.get("WXO_TOKEN")
    if not url:
        cfg = yaml.safe_load((Path.home() / ".config/orchestrate/config.yaml").read_text())
        url = buscar(cfg.get("environments", {}).get(ENV, {}), ["wxo_url", "url"])
    if not token:
        cred = yaml.safe_load((Path.home() / ".cache/orchestrate/credentials.yaml").read_text())
        token = buscar(cred.get("auth", {}).get(ENV, {}),
                       ["wxo_mcsp_token", "wxo_token", "token", "access_token"])
    if not url or not token:
        sys.exit("No encontré la URL o el token del ADK. Ejecute: orchestrate env activate securebank")
    return url.rstrip("/"), token


def http(metodo, url, token, cuerpo=None, headers=None):
    if not url.startswith("https://"):  # el token Bearer solo viaja cifrado; nunca file:// ni http://
        raise ValueError(f"URL no permitida: {url}")
    req = urllib.request.Request(url, method=metodo, data=json.dumps(cuerpo).encode() if cuerpo else None)  # noqa: S310 (esquema validado arriba)
    req.add_header("Authorization", f"Bearer {token}")
    req.add_header("Content-Type", "application/json")
    req.add_header("Accept", "application/json")
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=120) as r:  # noqa: S310 (esquema validado)
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        sys.exit(f"Error HTTP {e.code}: {e.read().decode()[:500]}")


def id_agente(base, token):
    agentes = http("GET", f"{base}/v1/orchestrate/agents", token)
    lista = agentes if isinstance(agentes, list) else agentes.get("agents", agentes.get("data", []))
    for a in lista:
        if a.get("name") == AGENTE:
            return a["id"]
    sys.exit(f"No encontré el agente '{AGENTE}'.")


def texto_respuesta(res):
    msg = (res.get("choices") or [{}])[0].get("message", {})
    contenido = msg.get("content")
    if isinstance(contenido, str):
        return contenido
    partes = []
    for c in contenido or []:
        if isinstance(c, dict):
            partes.append(c.get("text") or c.get("content") or "")
    return "\n".join(p for p in partes if p) or json.dumps(res, ensure_ascii=False)[:800]


def main():
    base, token = config_adk()
    agent_id = id_agente(base, token)
    url = f"{base}/v1/orchestrate/{agent_id}/chat/completions"
    hilo = None
    print(f"\n=== Chat con {AGENTE} (escriba 'salir' para terminar) ===\n")
    while True:
        try:
            pregunta = input("Tú: ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if not pregunta:
            continue
        if pregunta.lower() in ("salir", "exit", "quit"):
            break
        headers = {"X-IBM-THREAD-ID": hilo} if hilo else {}
        res = http("POST", url, token,
                   {"messages": [{"role": "user", "content": pregunta}], "stream": False},
                   headers)
        hilo = res.get("thread_id", hilo)
        print(f"\nSecureBank: {texto_respuesta(res)}\n")
    print("Chat terminado.")


if __name__ == "__main__":
    main()
