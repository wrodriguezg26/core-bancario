"""
SecureBank - Portal de conocimiento (RAG) con aprobación de cuatro ojos

- Usuarios CARGADOR y APROBADOR, login con contraseña + Google Authenticator (TOTP).
- El CARGADOR sube documentos (PDF, DOCX, MD, TXT): quedan PENDIENTES.
- Un APROBADOR distinto de quien subió lo aprueba o rechaza. La regla se valida
  en la aplicación, en una restricción CHECK y en un trigger de la base.
- Solo los documentos APROBADOS se fragmentan e indexan para la búsqueda.
- Toda acción queda en kb.auditoria.
- /api/buscar (con x-api-key) es lo que usa el MCP para el agente de información.
"""
import hashlib
import hmac
import html
import os
import secrets
import time
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import quote

import psycopg
from fastapi import FastAPI, File, Form, Header, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from psycopg.rows import dict_row

from extraccion import ArchivoInvalido, extraer_texto, fragmentar, fragmentos_de_chunks, tipo_archivo
from seguridad import paso_totp_valido, verificar_password

DSN = os.environ["DATABASE_URL"]
DOCS_API_KEY = os.environ["DOCS_API_KEY"]
MAX_BYTES = 10 * 1024 * 1024
SESION_SEG = 30 * 60
MAX_FALLOS, BLOQUEO_SEG = 5, 15 * 60


sesiones: dict[str, dict] = {}     # token -> {usuario, nombre, rol, csrf, expira}
fallos: dict[str, int] = {}
bloqueos: dict[str, float] = {}
ultimo_paso: dict[str, int] = {}


def db():
    return psycopg.connect(DSN, row_factory=dict_row)


def crear_esquema():
    sql = (Path(__file__).parent / "schema.sql").read_text(encoding="utf-8")
    for intento in range(30):
        try:
            with db() as c:
                c.execute(sql)
            return
        except psycopg.OperationalError:
            time.sleep(2)
    raise RuntimeError("No se pudo conectar a la base de datos")


@asynccontextmanager
async def ciclo_de_vida(_app):
    crear_esquema()  # al arrancar: el esquema kb es idempotente
    yield


app = FastAPI(title="SecureBank - Portal de conocimiento", docs_url=None, redoc_url=None, lifespan=ciclo_de_vida)


def auditar(c, usuario, accion, documento_id=None, detalle=None):
    c.execute("INSERT INTO kb.auditoria (usuario, accion, documento_id, detalle) VALUES (%s,%s,%s,%s)",
              (usuario, accion, documento_id, detalle))


@app.middleware("http")
async def cabeceras_seguridad(request: Request, call_next):
    resp = await call_next(request)
    resp.headers["Content-Security-Policy"] = "default-src 'self'; style-src 'self' 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'"
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Referrer-Policy"] = "no-referrer"
    resp.headers["Cache-Control"] = "no-store"
    return resp


# ------------------------------------------------------------------ sesión
def sesion_actual(request: Request):
    token = request.cookies.get("sb_sesion", "")
    s = sesiones.get(token)
    if not s or s["expira"] < time.time():
        sesiones.pop(token, None)
        return None
    s["expira"] = time.time() + SESION_SEG
    return s


def exigir(request: Request, rol: str | None = None):
    s = sesion_actual(request)
    if not s:
        raise HTTPException(303, headers={"Location": "/login"})
    if rol and s["rol"] != rol:
        raise HTTPException(403, "Su rol no permite esta acción")
    return s


def validar_csrf(s, csrf):
    if not hmac.compare_digest(s["csrf"], csrf or ""):
        raise HTTPException(403, "Token CSRF inválido")


# ------------------------------------------------------------------ html
E = html.escape
CSS = """
body{font-family:system-ui,Segoe UI,Arial,sans-serif;margin:0;background:#f4f5f7;color:#1d2433}
header{background:#0b3d6e;color:#fff;padding:12px 24px;display:flex;justify-content:space-between;align-items:center}
header a,header button{color:#fff;margin-left:16px;text-decoration:none;background:none;border:0;font:inherit;cursor:pointer}
main{max-width:1000px;margin:24px auto;padding:0 16px}
.card{background:#fff;border:1px solid #dde1e6;border-radius:8px;padding:20px;margin-bottom:16px}
table{width:100%;border-collapse:collapse;font-size:14px}th,td{text-align:left;padding:8px;border-bottom:1px solid #e5e7eb}
input,textarea,select{width:100%;padding:8px;margin:4px 0 12px;border:1px solid #c7ccd4;border-radius:6px;box-sizing:border-box;font:inherit}
.btn{background:#0b3d6e;color:#fff;border:0;padding:9px 18px;border-radius:6px;cursor:pointer;font:inherit;text-decoration:none;display:inline-block}
.btn.rojo{background:#b42318}.btn.gris{background:#667085}
.tag{padding:2px 8px;border-radius:10px;font-size:12px;font-weight:600}
.PENDIENTE{background:#fef0c7;color:#93370d}.APROBADO{background:#d1fadf;color:#05603a}
.RECHAZADO{background:#fee4e2;color:#912018}.REEMPLAZADO{background:#eaecf0;color:#344054}
.aviso{background:#fef0c7;border:1px solid #fdb022;padding:10px;border-radius:6px;margin-bottom:12px}
.error{background:#fee4e2;border:1px solid #f97066;padding:10px;border-radius:6px;margin-bottom:12px}
pre{white-space:pre-wrap;background:#f9fafb;border:1px solid #e5e7eb;padding:12px;border-radius:6px;max-height:480px;overflow:auto;font-size:13px}
"""


def pagina(titulo, cuerpo, s=None):
    menu = ""
    if s:
        menu = (f"<div>{E(s['nombre'])} · <b>{E(s['rol'])}</b>"
                f"<a href='/'>Documentos</a>"
                + ("<a href='/subir'>Subir documento</a>" if s["rol"] == "CARGADOR" else "")
                + "<a href='/auditoria'>Auditoría</a>"
                f"<form method='post' action='/logout' style='display:inline'>"
                f"<input type='hidden' name='csrf' value='{s['csrf']}'><button>Salir</button></form></div>")
    return HTMLResponse(
        f"<!doctype html><html lang='es'><head><meta charset='utf-8'><title>{E(titulo)} · SecureBank</title>"
        f"<style>{CSS}</style></head><body><header><b>SecureBank · Portal de conocimiento</b>{menu}</header>"
        f"<main>{cuerpo}</main></body></html>")


def fecha(v):
    return v.strftime("%Y-%m-%d %H:%M") if v else "—"


# ------------------------------------------------------------------ login
@app.get("/login", response_class=HTMLResponse)
def login_form(error: str = ""):
    msg = f"<div class='error'>{E(error)}</div>" if error else ""
    return pagina("Ingreso", f"""<div class='card' style='max-width:380px;margin:40px auto'>
      <h2>Ingreso</h2>{msg}
      <form method='post' action='/login' autocomplete='off'>
        <label>Usuario<input name='usuario' required maxlength='40'></label>
        <label>Contraseña<input name='password' type='password' required maxlength='128'></label>
        <label>Código de Google Authenticator<input name='codigo' inputmode='numeric' pattern='[0-9]{{6}}' maxlength='6' required></label>
        <button class='btn'>Ingresar</button></form></div>""")


@app.post("/login")
def login(usuario: str = Form(...), password: str = Form(...), codigo: str = Form(...)):
    u = usuario.strip().lower()[:40]
    ahora = time.time()
    if bloqueos.get(u, 0) > ahora:
        return RedirectResponse("/login?error=Usuario+bloqueado+temporalmente.+Intente+en+15+minutos.", 303)
    with db() as c:
        row = c.execute("SELECT * FROM kb.usuarios WHERE usuario=%s AND activo", (u,)).fetchone()
        paso = paso_totp_valido(row["totp_secret"], codigo, ahora) if row else None
        ok = bool(row) and verificar_password(password, row["pwd_hash"]) and paso is not None \
            and paso > ultimo_paso.get(u, -1)
        if not ok:
            fallos[u] = fallos.get(u, 0) + 1
            if fallos[u] >= MAX_FALLOS:
                fallos.pop(u, None)
                bloqueos[u] = ahora + BLOQUEO_SEG
                auditar(c, u, "login_bloqueado", detalle=f"{MAX_FALLOS} intentos fallidos")
            else:
                auditar(c, u, "login_fallido")
            return RedirectResponse("/login?error=Usuario,+contrase%C3%B1a+o+c%C3%B3digo+incorrectos.", 303)
        fallos.pop(u, None)
        ultimo_paso[u] = paso
        auditar(c, u, "login_ok")
    token = secrets.token_urlsafe(32)
    sesiones[token] = {"usuario": u, "nombre": row["nombre"], "rol": row["rol"],
                       "csrf": secrets.token_urlsafe(24), "expira": ahora + SESION_SEG}
    resp = RedirectResponse("/", 303)
    resp.set_cookie("sb_sesion", token, httponly=True, samesite="strict", max_age=SESION_SEG)
    return resp


@app.post("/logout")
def logout(request: Request, csrf: str = Form("")):
    s = exigir(request)
    validar_csrf(s, csrf)
    sesiones.pop(request.cookies.get("sb_sesion", ""), None)
    with db() as c:
        auditar(c, s["usuario"], "logout")
    resp = RedirectResponse("/login", 303)
    resp.delete_cookie("sb_sesion")
    return resp


# ------------------------------------------------------------------ documentos
@app.get("/", response_class=HTMLResponse)
def inicio(request: Request, msg: str = ""):
    s = exigir(request)
    with db() as c:
        docs = c.execute("""SELECT id, titulo, version, estado, subido_por, subido_en, revisado_por, revisado_en
                            FROM kb.documentos ORDER BY (estado='PENDIENTE') DESC, subido_en DESC""").fetchall()
    filas = "".join(
        f"<tr><td><a href='/documento/{d['id']}'>{E(d['titulo'])}</a></td><td>v{d['version']}</td>"
        f"<td><span class='tag {d['estado']}'>{d['estado']}</span></td><td>{E(d['subido_por'])}<br><small>{fecha(d['subido_en'])}</small></td>"
        f"<td>{E(d['revisado_por'] or '—')}<br><small>{fecha(d['revisado_en'])}</small></td></tr>" for d in docs)
    pendientes = sum(1 for d in docs if d["estado"] == "PENDIENTE")
    aviso = ""
    if s["rol"] == "APROBADOR" and pendientes:
        aviso = f"<div class='aviso'>Hay {pendientes} documento(s) pendiente(s) de revisión.</div>"
    ok = f"<div class='aviso'>{E(msg)}</div>" if msg else ""
    return pagina("Documentos", f"""{ok}{aviso}<div class='card'><h2>Documentos</h2>
      <p>Solo los documentos <b>APROBADOS</b> están disponibles para el agente de información.</p>
      <table><tr><th>Título</th><th>Versión</th><th>Estado</th><th>Subido por</th><th>Revisado por</th></tr>
      {filas or "<tr><td colspan='5'>Aún no hay documentos.</td></tr>"}</table></div>""", s)


@app.get("/subir", response_class=HTMLResponse)
def subir_form(request: Request, error: str = ""):
    s = exigir(request, "CARGADOR")
    msg = f"<div class='error'>{E(error)}</div>" if error else ""
    return pagina("Subir documento", f"""<div class='card'><h2>Subir documento</h2>{msg}
      <p>El documento quedará <b>PENDIENTE</b> hasta que otro usuario con rol APROBADOR lo revise.
      Si ya existe un documento con el mismo título, se crea una nueva versión.</p>
      <form method='post' action='/subir' enctype='multipart/form-data'>
        <input type='hidden' name='csrf' value='{s['csrf']}'>
        <label>Título<input name='titulo' required maxlength='120'></label>
        <label>Descripción<textarea name='descripcion' rows='3' maxlength='500'></textarea></label>
        <label>Archivo (PDF, DOCX, MD, TXT o JSONL de chunks; máximo 10 MB)<input type='file' name='archivo' required accept='.pdf,.docx,.md,.txt,.jsonl'></label>
        <button class='btn'>Subir para aprobación</button></form></div>""", s)


@app.post("/subir")
async def subir(request: Request, csrf: str = Form(""), titulo: str = Form(...),
                descripcion: str = Form(""), archivo: UploadFile = File(...)):
    s = exigir(request, "CARGADOR")
    validar_csrf(s, csrf)
    titulo = " ".join(titulo.split())[:120]
    contenido = await archivo.read(MAX_BYTES + 1)
    nombre = Path(archivo.filename or "archivo").name[:200]
    try:
        if not titulo:
            raise ArchivoInvalido("El título es obligatorio.")
        if len(contenido) > MAX_BYTES:
            raise ArchivoInvalido("El archivo supera los 10 MB.")
        tipo = tipo_archivo(nombre, contenido)
        texto = extraer_texto(tipo, contenido)
    except ArchivoInvalido as e:
        return RedirectResponse(f"/subir?error={quote(str(e))}", 303)
    with db() as c:
        version = c.execute("SELECT COALESCE(MAX(version),0)+1 AS v FROM kb.documentos WHERE titulo=%s",
                            (titulo,)).fetchone()["v"]
        doc = c.execute("""INSERT INTO kb.documentos (titulo, version, descripcion, archivo_nombre, tipo, tamano,
                           sha256, contenido, texto, subido_por) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
                        (titulo, version, descripcion[:500], nombre, tipo, len(contenido),
                         hashlib.sha256(contenido).hexdigest(), contenido, texto, s["usuario"])).fetchone()
        auditar(c, s["usuario"], "subir", doc["id"], f"{titulo} v{version} ({nombre}, {len(contenido)} bytes)")
    return RedirectResponse(f"/?msg=Documento+enviado+a+aprobaci%C3%B3n+(v{version}).", 303)


@app.get("/documento/{doc_id}", response_class=HTMLResponse)
def ver_documento(request: Request, doc_id: int, error: str = ""):
    s = exigir(request)
    with db() as c:
        d = c.execute("SELECT * FROM kb.documentos WHERE id=%s", (doc_id,)).fetchone()
        if not d:
            raise HTTPException(404, "Documento no encontrado")
        nfrag = c.execute("SELECT count(*) AS n FROM kb.fragmentos WHERE documento_id=%s", (doc_id,)).fetchone()["n"]
    acciones = ""
    if d["estado"] == "PENDIENTE" and s["rol"] == "APROBADOR":
        if d["subido_por"] == s["usuario"]:
            acciones = "<div class='error'>Usted subió este documento: debe revisarlo otro aprobador.</div>"
        else:
            acciones = f"""<form method='post' action='/documento/{doc_id}/revisar'>
              <input type='hidden' name='csrf' value='{s['csrf']}'>
              <label>Comentario de la revisión<textarea name='comentario' rows='2' maxlength='500'></textarea></label>
              <button class='btn' name='decision' value='APROBADO'>Aprobar y publicar</button>
              <button class='btn rojo' name='decision' value='RECHAZADO'>Rechazar</button></form>"""
    err = f"<div class='error'>{E(error)}</div>" if error else ""
    vista = E(d["texto"][:8000]) + ("\n\n[… vista previa recortada …]" if len(d["texto"]) > 8000 else "")
    return pagina(d["titulo"], f"""{err}<div class='card'>
      <h2>{E(d['titulo'])} <small>v{d['version']}</small> <span class='tag {d['estado']}'>{d['estado']}</span></h2>
      <p>{E(d['descripcion'] or '')}</p>
      <table>
        <tr><th>Archivo</th><td>{E(d['archivo_nombre'])} ({d['tipo'].upper()}, {d['tamano']:,} bytes)
            · <a href='/documento/{doc_id}/descargar'>Descargar original</a></td></tr>
        <tr><th>SHA-256</th><td><code>{d['sha256']}</code></td></tr>
        <tr><th>Subido por</th><td>{E(d['subido_por'])} · {fecha(d['subido_en'])}</td></tr>
        <tr><th>Revisado por</th><td>{E(d['revisado_por'] or '—')} · {fecha(d['revisado_en'])}</td></tr>
        <tr><th>Comentario</th><td>{E(d['comentario'] or '—')}</td></tr>
        <tr><th>Fragmentos indexados</th><td>{nfrag}</td></tr>
      </table></div>
      <div class='card'>{acciones}<h3>Texto extraído (lo que leerá el agente)</h3><pre>{vista}</pre></div>""", s)


@app.get("/documento/{doc_id}/descargar")
def descargar(request: Request, doc_id: int):
    s = exigir(request)
    with db() as c:
        d = c.execute("SELECT archivo_nombre, tipo, contenido FROM kb.documentos WHERE id=%s", (doc_id,)).fetchone()
        if not d:
            raise HTTPException(404)
        auditar(c, s["usuario"], "descargar", doc_id)
    mime = {"pdf": "application/pdf", "md": "text/markdown", "txt": "text/plain",
            "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            "jsonl": "application/x-ndjson"}[d["tipo"]]
    nombre = "".join(ch for ch in d["archivo_nombre"] if ch.isalnum() or ch in "._- ") or "documento"
    return Response(bytes(d["contenido"]), media_type=mime,
                    headers={"Content-Disposition": f'attachment; filename="{nombre}"'})


@app.post("/documento/{doc_id}/revisar")
def revisar(request: Request, doc_id: int, csrf: str = Form(""), decision: str = Form(...),
            comentario: str = Form("")):
    s = exigir(request, "APROBADOR")
    validar_csrf(s, csrf)
    if decision not in ("APROBADO", "RECHAZADO"):
        raise HTTPException(400, "Decisión inválida")
    with db() as c:
        d = c.execute("SELECT * FROM kb.documentos WHERE id=%s FOR UPDATE", (doc_id,)).fetchone()
        if not d:
            raise HTTPException(404)
        if d["estado"] != "PENDIENTE":
            return RedirectResponse(f"/documento/{doc_id}?error=El+documento+ya+fue+revisado.", 303)
        if d["subido_por"] == s["usuario"]:
            auditar(c, s["usuario"], "intento_autoaprobacion", doc_id, "Bloqueado por regla de cuatro ojos")
            c.commit()
            return RedirectResponse(f"/documento/{doc_id}?error=No+puede+revisar+un+documento+que+usted+subi%C3%B3.", 303)
        c.execute("""UPDATE kb.documentos SET estado=%s, revisado_por=%s, revisado_en=now(), comentario=%s
                     WHERE id=%s""", (decision, s["usuario"], comentario[:500], doc_id))
        detalle = f"{d['titulo']} v{d['version']}"
        if decision == "APROBADO":
            anteriores = c.execute("""UPDATE kb.documentos SET estado='REEMPLAZADO'
                                      WHERE titulo=%s AND estado='APROBADO' AND id<>%s RETURNING id""",
                                   (d["titulo"], doc_id)).fetchall()
            for a in anteriores:
                c.execute("DELETE FROM kb.fragmentos WHERE documento_id=%s", (a["id"],))
            frags = (fragmentos_de_chunks(d["titulo"], bytes(d["contenido"])) if d["tipo"] == "jsonl"
                     else fragmentar(d["titulo"], d["texto"]))
            for i, t in enumerate(frags):
                c.execute("INSERT INTO kb.fragmentos (documento_id, orden, texto) VALUES (%s,%s,%s)", (doc_id, i, t))
            detalle += f" · {len(frags)} fragmentos indexados"
            if anteriores:
                detalle += f" · reemplaza a {len(anteriores)} versión(es)"
        auditar(c, s["usuario"], decision.lower(), doc_id, detalle)
    return RedirectResponse(f"/?msg=Documento+{decision.lower()}.", 303)


@app.get("/auditoria", response_class=HTMLResponse)
def ver_auditoria(request: Request):
    s = exigir(request)
    with db() as c:
        rows = c.execute("SELECT * FROM kb.auditoria ORDER BY id DESC LIMIT 300").fetchall()
    filas = "".join(f"<tr><td>{fecha(r['fecha'])}</td><td>{E(r['usuario'] or '')}</td><td>{E(r['accion'])}</td>"
                    f"<td>{r['documento_id'] or ''}</td><td>{E(r['detalle'] or '')}</td></tr>" for r in rows)
    return pagina("Auditoría", f"""<div class='card'><h2>Auditoría</h2><p>Últimas 300 acciones (hora UTC).</p>
      <table><tr><th>Fecha</th><th>Usuario</th><th>Acción</th><th>Doc</th><th>Detalle</th></tr>{filas}</table></div>""", s)


# ------------------------------------------------------------------ API interna para el MCP
@app.get("/api/buscar")
def api_buscar(q: str = "", limite: int = 5, x_api_key: str = Header("")):
    if not hmac.compare_digest(x_api_key, DOCS_API_KEY):
        raise HTTPException(401, "API key inválida")
    q = q.strip()[:300]
    limite = max(1, min(limite, 8))
    if not q:
        return []
    with db() as c:
        lex = c.execute("SELECT array_agg(lexeme) AS l FROM unnest(to_tsvector('kb.es', %s))", (q,)).fetchone()["l"]
        if not lex:
            return []
        consulta = " | ".join("'" + x.replace("'", "''") + "'" for x in lex)
        rows = c.execute("""
            SELECT d.titulo, d.version, d.revisado_por, d.revisado_en, f.texto,
                   ts_rank_cd(f.tsv, query, 32) AS relevancia
            FROM kb.fragmentos f JOIN kb.documentos d ON d.id = f.documento_id,
                 to_tsquery('simple', %s) query
            WHERE d.estado = 'APROBADO' AND f.tsv @@ query
            ORDER BY relevancia DESC, f.orden LIMIT %s""", (consulta, limite)).fetchall()
    return [{"documento": r["titulo"], "version": r["version"], "aprobado_por": r["revisado_por"],
             "aprobado_en": r["revisado_en"].strftime("%Y-%m-%d"), "fragmento": r["texto"],
             "relevancia": round(float(r["relevancia"]), 4)} for r in rows]


@app.get("/api/fragmentos")
def api_fragmentos(x_api_key: str = Header("")):
    """Fragmentos de documentos APROBADOS, para el índice semántico del MCP."""
    if not hmac.compare_digest(x_api_key, DOCS_API_KEY):
        raise HTTPException(401, "API key inválida")
    with db() as c:
        rows = c.execute("""SELECT f.id, f.texto, d.titulo, d.version, d.revisado_por, d.revisado_en
                            FROM kb.fragmentos f JOIN kb.documentos d ON d.id = f.documento_id
                            WHERE d.estado = 'APROBADO' ORDER BY f.id""").fetchall()
    return [{"id": r["id"], "texto": r["texto"], "documento": r["titulo"], "version": r["version"],
             "aprobado_por": r["revisado_por"], "aprobado_en": r["revisado_en"].strftime("%Y-%m-%d")}
            for r in rows]


@app.get("/health")
def health():
    with db() as c:
        c.execute("SELECT 1")
    return {"status": "ok"}


@app.exception_handler(HTTPException)
def errores(request: Request, exc: HTTPException):
    if exc.status_code == 303:
        return RedirectResponse(exc.headers["Location"], 303)
    if request.url.path.startswith("/api/"):
        return JSONResponse({"error": exc.detail}, exc.status_code)
    return pagina("Error", f"<div class='card'><div class='error'>{E(str(exc.detail))}</div><a class='btn gris' href='/'>Volver</a></div>",
                  sesion_actual(request))
