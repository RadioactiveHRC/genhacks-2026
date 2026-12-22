# Working together
1. **Never push to `main`.** Branch (`feat/layer2-ocr`), push, open a PR; the other person reviews and merges.
2. `git checkout main && git pull` before starting anything.
3. Stay in your owned folders (`docs/PLAN.md`). Shared Report JSON changes need both of you to agree.
4. Commit small and often with clear messages.
5. `pytest` green before merging (`pip install -c constraints.txt -r requirements-dev.txt`, on Python 3.12 to 3.14, which the pinned versions support; CI runs it on every PR, along with a 512 MB Docker smoke test). Re-test `docker run --memory=512m` after adding dependencies.
6. Start Claude Code sessions with "Read CLAUDE.md and docs/PLAN.md".
7. No real PII and no secrets in the repo. Benign real-world PDFs must be public samples, with their source URLs listed in `data/benign/SOURCES.md`.
