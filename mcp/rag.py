"""
RAG semántico de SecureBank, adaptado de generar_embeddings.py del equipo.

Se conserva del código original:
  - los dos proveedores de embeddings: "local" (sentence-transformers,
    paraphrase-multilingual-MiniLM-L12-v2) y "openai" (text-embedding-3-small);
  - el almacenamiento en Chroma (PersistentClient + upsert por id) y la búsqueda por vector.

Cambios para cumplir la regla de cuatro ojos:
  - La colección ya no se llena desde un chunks.jsonl local: se sincroniza cada minuto
    con el portal de conocimiento y SOLO contiene fragmentos de documentos APROBADOS.
  - Si un documento se reemplaza por una versión nueva, sus fragmentos salen del índice.
  - El modelo se carga una sola vez y se reutiliza (el original lo cargaba en cada llamada).
"""
import logging
import os
import threading
import time

import chromadb
import httpx

PROVIDER = os.environ.get("EMBEDDINGS_PROVIDER", "local").lower()
MODELO_LOCAL = "paraphrase-multilingual-MiniLM-L12-v2"
MODELO_OPENAI = "text-embedding-3-small"
CHROMA_DIR = os.environ.get("CHROMA_DIR", "/app/chroma")
COLECCION = f"kb_aprobada_{PROVIDER}"   # un índice por proveedor: los vectores no son compatibles
DOCS_URL = os.environ.get("DOCS_URL", "http://docs:8200")
DOCS_API_KEY = os.environ.get("DOCS_API_KEY", "")
SIMILITUD_MIN = float(os.environ.get("RAG_SIMILITUD_MIN", "0.35"))
INTERVALO_SYNC = int(os.environ.get("RAG_INTERVALO_SYNC", "60"))

log = logging.getLogger("rag")
_modelo = None
_lock_modelo = threading.Lock()
_db = None
estado = {"listo": False, "fragmentos": 0, "ultima_sync": None, "error": None}


# ------------------------------------------------------------------ embeddings (del código original)
def embeddings_openai(textos):
    from openai import OpenAI
    if not os.environ.get("OPENAI_API_KEY"):
        raise RuntimeError("Define OPENAI_API_KEY en el entorno.")
    cliente = OpenAI(api_key=os.environ["OPENAI_API_KEY"])
    res = cliente.embeddings.create(model=MODELO_OPENAI, input=textos)
    return [x.embedding for x in res.data]


def embeddings_local(textos):
    global _modelo
    with _lock_modelo:
        if _modelo is None:
            from sentence_transformers import SentenceTransformer
            _modelo = SentenceTransformer(MODELO_LOCAL)
        return _modelo.encode(textos, normalize_embeddings=True).tolist()


def embeddings(textos):
    return embeddings_openai(textos) if PROVIDER == "openai" else embeddings_local(textos)


# ------------------------------------------------------------------ Chroma
def coleccion():
    global _db
    if _db is None:
        _db = chromadb.PersistentClient(path=CHROMA_DIR,
                                        settings=chromadb.Settings(anonymized_telemetry=False))
    return _db.get_or_create_collection(COLECCION, metadata={"hnsw:space": "cosine"})


def sincronizar():
    """Deja el índice igual al conjunto de fragmentos aprobados del portal."""
    r = httpx.get(f"{DOCS_URL}/api/fragmentos", headers={"x-api-key": DOCS_API_KEY}, timeout=30)
    r.raise_for_status()
    aprobados = {str(f["id"]): f for f in r.json()}
    col = coleccion()
    existentes = set(col.get(include=[])["ids"])
    sobran = list(existentes - set(aprobados))
    if sobran:
        col.delete(ids=sobran)
    faltan = [aprobados[i] for i in aprobados if i not in existentes]
    for i in range(0, len(faltan), 32):
        lote = faltan[i:i + 32]
        col.upsert(ids=[str(f["id"]) for f in lote],
                   embeddings=embeddings([f["texto"] for f in lote]),
                   documents=[f["texto"] for f in lote],
                   metadatas=[{"documento": f["documento"], "version": f["version"],
                               "aprobado_por": f["aprobado_por"], "aprobado_en": f["aprobado_en"]}
                              for f in lote])
    estado.update(listo=True, fragmentos=col.count(), ultima_sync=time.strftime("%Y-%m-%d %H:%M:%S"),
                  error=None)
    if sobran or faltan:
        log.info("RAG sincronizado: +%d fragmentos, -%d fragmentos, total %d",
                 len(faltan), len(sobran), estado["fragmentos"])


def bucle_sincronizacion():
    if not DOCS_API_KEY:
        estado["error"] = "DOCS_API_KEY no configurada"
        return
    while True:
        try:
            sincronizar()
        except Exception as e:  # el portal puede estar arrancando
            estado["error"] = str(e)[:200]
            log.warning("Sincronización RAG fallida: %s", estado["error"])
        time.sleep(INTERVALO_SYNC)


def iniciar():
    threading.Thread(target=bucle_sincronizacion, daemon=True, name="rag-sync").start()


def buscar(pregunta: str, k: int = 5):
    """Búsqueda semántica (equivale a buscar() del código original)."""
    col = coleccion()
    if col.count() == 0:
        return []
    vector = embeddings([pregunta])[0]
    res = col.query(query_embeddings=[vector], n_results=min(k, col.count()),
                    include=["documents", "metadatas", "distances"])
    salida = []
    for doc, meta, dist in zip(res["documents"][0], res["metadatas"][0], res["distances"][0]):
        similitud = round(1 - float(dist), 4)
        if similitud >= SIMILITUD_MIN:
            salida.append({"documento": meta["documento"], "version": meta["version"],
                           "aprobado_por": meta["aprobado_por"], "aprobado_en": meta["aprobado_en"],
                           "fragmento": doc, "similitud": similitud})
    return salida
