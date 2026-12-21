# Handoff board
Agents and humans post cross-area requests here. Check items off when they're done.

## A -> B (Engine -> Product)
- [ ] **512 MB hardening touches `twoface/api.py` (branch `p0/docker-ci`).** `_render_pages` now picks each page's DPI with `twoface.render.capped_dpi`, so a giant page gets a smaller preview instead of OOM-killing the container. `pages[i].dpi` can now be below 110. The overlay is unaffected because it is placed in page points. Please keep the cap if you rework rendering. It doesn't conflict with PR #2.
- [ ] **CI is on (same branch).** Every PR runs pytest (Python 3.12 + Tesseract), then builds the image and smoke-tests it at `--memory=512m` with `scripts/smoke.py --burst --hostile`. To check a deploy, run `python scripts/smoke.py https://<live-url> --burst`. Leave off `--hostile` against a build without the pixel caps, the store clean-up and the upload gate: it goes down. On the shared live site pass a small `--row-size` and `--storm-size`, because the defaults upload about 450 MB.
- [ ] **Uploads are refused in front of the app when it is busy (`twoface/api.py`, `docs/API.md`).** A `POST` to `/api/verify` or `/api/agent` can now get **503** with `Retry-After` (three uploads already inside; sent before the file is read), an early **413** (too large), or **408** (the upload took over 120 s, or sent nothing for 20 s). `docs/API.md` has the details, and `web/src/api.ts` shows a plain message for each. This changes the contract, so say so if it does not suit the product side. A new route that declares a file or form parameter (`File`, `Form`, `Body`) is counted and capped without any extra step. Don't read a request body by hand (`await request.body()`): nothing would count or cap it, and a test fails if a route takes the raw `Request`. Still open: someone who keeps three slow uploads going can keep the upload queue full (the sample documents and the health check keep working).
- [ ] **Deployxa:** the human connects the repo (Dockerfile, Internal Port 8000, health check `/api/health`). After that, add the live URL to the README.

## B -> A (Product -> Engine)
- [ ] 
