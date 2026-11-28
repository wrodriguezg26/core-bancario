FROM python:3.12-slim
WORKDIR /app
ENV PIP_NO_CACHE_DIR=1 HF_HOME=/app/hf ANONYMIZED_TELEMETRY=False PYTHONUNBUFFERED=1
COPY requirements.txt .
# PyTorch solo CPU (mucho más liviano) y luego el resto de dependencias
RUN pip install torch --index-url https://download.pytorch.org/whl/cpu && pip install -r requirements.txt
# El modelo de embeddings queda dentro de la imagen: no se descarga en cada arranque
RUN python -c "from sentence_transformers import SentenceTransformer; SentenceTransformer('paraphrase-multilingual-MiniLM-L12-v2')"
RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin app \
 && mkdir -p /app/logs /app/chroma && chown -R 10001 /app/logs /app/chroma /app/hf
COPY server.py tarjetas.py rag.py test_mcp.py enrolar.py ./
USER 10001
EXPOSE 8100
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8100/health', timeout=4)" || exit 1
CMD ["python", "server.py"]
