# Stage 1: build the web app.
FROM node:22-slim AS web
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci
COPY web/ ./
RUN npm run build

# Stage 2: API + built web, small enough for a 512 MB container.
FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
# Tesseract binary only (English model included); clean apt lists to keep the image small.
RUN apt-get update \
    && apt-get install -y --no-install-recommends tesseract-ocr \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY twoface/ twoface/
COPY attacks/ attacks/
COPY agents/ agents/
COPY eval/ eval/
COPY mcp_server/ mcp_server/
COPY fixtures/ fixtures/
# The three demo PDFs (also downloadable from the UI).
COPY samples/ samples/
COPY --from=web /web/dist web/dist
RUN useradd --create-home --uid 10001 app && chown -R app /app
USER app
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s \
  CMD python -c "import os,urllib.request;urllib.request.urlopen('http://127.0.0.1:%s/api/health' % os.environ.get('PORT','8000'))" || exit 1
# One Tesseract thread per process: each crop is one short line, so extra threads gain
# nothing, and concurrent requests would otherwise each start one OpenMP thread per CPU.
# Tesseract's docs recommend this setting whenever several Tesseract processes run at once.
ENV OMP_THREAD_LIMIT=1
# Give big blocks of memory back to the system when they are freed. Left alone, glibc raises
# its own threshold to the size of the biggest block freed so far (up to 32 MB): after the
# first 25 MB page picture, later ones are cut from the heap and stay with the process. A set
# value switches that off: a block of 1 MB or more that the heap cannot supply from what it
# already holds gets a mapping of its own, and that goes back to the system when it is freed.
ENV MALLOC_MMAP_THRESHOLD_=1048576
CMD sh -c "uvicorn twoface.api:app --host 0.0.0.0 --port ${PORT:-8000} --workers 1"
