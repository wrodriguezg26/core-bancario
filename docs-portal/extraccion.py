"""Extracción de texto de los documentos y división en fragmentos para el RAG."""
import io
import json
import re

TIPOS = {".pdf": "pdf", ".docx": "docx", ".md": "md", ".txt": "txt", ".jsonl": "jsonl"}
MAX_CHUNKS = 5000
MAX_FRAGMENTO = 900


class ArchivoInvalido(Exception):
    pass


def tipo_archivo(nombre: str, contenido: bytes) -> str:
    ext = ("." + nombre.rsplit(".", 1)[-1].lower()) if "." in nombre else ""
    tipo = TIPOS.get(ext)
    if not tipo:
        raise ArchivoInvalido("Formato no permitido. Use PDF, DOCX, MD, TXT o JSONL (chunks).")
    # Verificación de firma: la extensión sola no basta
    if tipo == "pdf" and not contenido.startswith(b"%PDF"):
        raise ArchivoInvalido("El archivo no es un PDF válido.")
    if tipo == "docx" and not contenido.startswith(b"PK\x03\x04"):
        raise ArchivoInvalido("El archivo no es un DOCX válido.")
    if tipo in ("md", "txt", "jsonl") and b"\x00" in contenido[:4096]:
        raise ArchivoInvalido("El archivo de texto contiene datos binarios.")
    return tipo


def leer_chunks(contenido: bytes) -> list[dict]:
    """Formato del equipo (chunks.jsonl): una línea JSON por fragmento con al menos "texto";
    opcionales "id", "documento", "seccion", "pagina"."""
    chunks = []
    for n, linea in enumerate(contenido.decode("utf-8", errors="strict").splitlines(), 1):
        if not linea.strip():
            continue
        try:
            c = json.loads(linea)
        except json.JSONDecodeError:
            raise ArchivoInvalido(f"Línea {n} del JSONL no es JSON válido.")
        texto = c.get("texto") if isinstance(c, dict) else None
        if not isinstance(texto, str) or not texto.strip() or len(texto) > 8000:
            raise ArchivoInvalido(f"Línea {n}: falta el campo 'texto' o es demasiado largo.")
        chunks.append({"texto": texto.strip(), "documento": str(c.get("documento", ""))[:200],
                       "pagina": str(c.get("pagina", ""))[:10]})
        if len(chunks) > MAX_CHUNKS:
            raise ArchivoInvalido(f"El JSONL supera {MAX_CHUNKS} fragmentos.")
    if not chunks:
        raise ArchivoInvalido("El JSONL no tiene fragmentos.")
    return chunks


def fragmentos_de_chunks(titulo: str, contenido: bytes) -> list[str]:
    """Respeta el fragmentado del equipo y agrega el contexto (documento y página)."""
    salida = []
    for c in leer_chunks(contenido):
        ref = " · ".join(x for x in (c["documento"], f"pág. {c['pagina']}" if c["pagina"] else "") if x)
        salida.append(f"[{titulo}" + (f" > {ref}" if ref else "") + "]\n" + c["texto"])
    return salida


def extraer_texto(tipo: str, contenido: bytes) -> str:
    if tipo == "jsonl":
        try:
            return "\n\n".join(c["texto"] for c in leer_chunks(contenido))
        except UnicodeDecodeError:
            raise ArchivoInvalido("El JSONL debe estar en UTF-8.")
    if tipo == "pdf":
        from pypdf import PdfReader
        lector = PdfReader(io.BytesIO(contenido))
        texto = "\n\n".join((p.extract_text() or "") for p in lector.pages)
    elif tipo == "docx":
        import docx
        d = docx.Document(io.BytesIO(contenido))
        partes = []
        for p in d.paragraphs:
            if not p.text.strip():
                continue
            estilo = (p.style.name or "").lower() if p.style is not None else ""
            if estilo.startswith(("heading", "título", "titulo")):
                nivel = "".join(ch for ch in estilo if ch.isdigit()) or "1"
                partes.append("#" * min(int(nivel), 6) + " " + p.text.strip())
            else:
                partes.append(p.text.strip())
        for tabla in d.tables:
            for fila in tabla.rows:
                partes.append(" | ".join(c.text.strip() for c in fila.cells))
        texto = "\n\n".join(partes)
    else:
        texto = contenido.decode("utf-8", errors="replace")
    texto = re.sub(r"[ \t]+\n", "\n", texto).strip()
    if len(texto) < 20:
        raise ArchivoInvalido("No se pudo extraer texto del archivo (¿es un PDF escaneado?).")
    return texto


def fragmentar(titulo: str, texto: str) -> list[str]:
    """Divide por párrafos respetando ~900 caracteres; cada fragmento lleva su contexto
    (título del documento y sección) para que el resultado se entienda solo."""
    fragmentos, actual, seccion = [], [], ""

    def cerrar():
        if actual:
            cab = f"[{titulo}" + (f" > {seccion}" if seccion else "") + "]\n"
            fragmentos.append(cab + "\n".join(actual))
            actual.clear()

    for parrafo in re.split(r"\n\s*\n", texto):
        p = parrafo.strip()
        if not p:
            continue
        if p.startswith("#"):
            cerrar()
            seccion = p.lstrip("#").strip()
            continue
        # Párrafos muy largos se cortan por oraciones
        piezas = [p] if len(p) <= MAX_FRAGMENTO else re.split(r"(?<=[.!?])\s+", p)
        for pieza in piezas:
            while len(pieza) > MAX_FRAGMENTO:
                cerrar()
                actual.append(pieza[:MAX_FRAGMENTO])
                pieza = pieza[MAX_FRAGMENTO:]
            if sum(len(x) for x in actual) + len(pieza) > MAX_FRAGMENTO:
                cerrar()
            actual.append(pieza)
    cerrar()
    return fragmentos
