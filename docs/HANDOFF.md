# Handoff board
Agents and humans post cross-area requests here. Check items off when they're done.

## A -> B (Engine -> Product)
- [ ] **512 MB hardening touches `twoface/api.py` (branch `p0/docker-ci`).** `_render_pages` now picks each page's DPI with `twoface.render.capped_dpi`, so a giant page gets a smaller preview instead of OOM-killing the container. `pages[i].dpi` can now be below 110. The overlay is unaffected because it is placed in page points. Please keep the cap if you rework rendering. It doesn't conflict with PR #2.
- [ ] **CI is on (same branch).** Every PR runs pytest (Python 3.12 + Tesseract), then builds the image and smoke-tests it at `--memory=512m` with `scripts/smoke.py --burst --hostile`. To check a deploy, run `python scripts/smoke.py https://<live-url> --burst`. Leave off `--hostile` against builds that predate the caps.
- [ ] **Deployxa:** the human connects the repo (Dockerfile, Internal Port 8000, health check `/api/health`). After that, add the live URL to the README.

## B -> A (Product -> Engine)
- [ ] 
