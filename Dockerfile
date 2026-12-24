# Both base images are pinned by digest, so a rebuild cannot move to a newer one on its own.
# Each digest is the tag's multi-architecture index (amd64 and arm64), as Docker Hub's registry
# served it on 2026-12-22 and as CI run 50920809682 resolved it.

# Stage 1: build the web app.
FROM node:22-slim@sha256:c88745c2d38bc82ba20d2bdfdb18423b1d2b8968dbcfc6dbae140044ed14b31e AS web
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci
COPY web/ ./
RUN npm run build

# Stage 2: API + built web, small enough for a 512 MB container.
FROM python:3.12-slim@sha256:d348349087e79cfc52b4a3eda389c62ff9cee8f71f01cafb9e0f4e3e7eb70c14
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
# Tesseract binary only (English model included); clean apt lists to keep the image small.
RUN apt-get update \
    && apt-get install -y --no-install-recommends tesseract-ocr \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt constraints.txt ./
RUN pip install --no-cache-dir -c constraints.txt -r requirements.txt
COPY twoface/ twoface/
COPY attacks/ attacks/
COPY agents/ agents/
COPY eval/ eval/
COPY mcp_server/ mcp_server/
COPY fixtures/ fixtures/
# The three demo PDFs (also downloadable from the UI).
COPY samples/ samples/
COPY --from=web /web/dist web/dist
# PYTHONDONTWRITEBYTECODE is set, so without this every sandbox child would compile our own
# modules again, at each upload. The base image also ships the standard library without
# bytecode, and compiling what one check imports of it took 0.2 s of a laptop's CPU. (The
# pattern leaves out files that are broken on purpose, as CPython's own install does.)
RUN python -m compileall -q -x 'bad_coding|badsyntax|site-packages' \
    "$(python -c 'import sysconfig; print(sysconfig.get_path("stdlib"))')"
RUN python -m compileall -q twoface agents attacks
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
# Check each upload in a child process of its own, which is killed when it passes a limit of
# memory, time or answer size (twoface/sandbox.py). Without it a PDF of a few KB can take
# gigabytes, or hold the server for over a minute. Off unless set: the tests patch names
# inside twoface.api, and a patch cannot reach a child process.
ENV TWOFACE_SANDBOX=1
# 90 seconds for one upload, not the default 60. On Deployxa's free plan (half a CPU) our poisoned
# sample invoice took about a minute while Tesseract was started once per number (now it is loaded
# once per upload, twoface/ocr_library.py), and other files need more. The proxy in front of the site gave up after about 125 s
# (measured on Dec 23), and that includes the upload itself and the wait in the queue.
ENV TWOFACE_SANDBOX_SECONDS=90
# Check the three demo documents now, with the engine this image ships, and let the demo routes
# use the reports: live, one demo click took 28 to 75 s on that plan. The build fails if a demo
# does not get its expected verdict. (twoface/stored.py)
RUN python -m twoface.stored /app/stored-demos.json
ENV TWOFACE_STORED_DEMOS=/app/stored-demos.json
CMD sh -c "uvicorn twoface.api:app --host 0.0.0.0 --port ${PORT:-8000} --workers 1"
