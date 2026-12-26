# Judge Q&A prep

Short answers for live judging or Devpost comments. Every number comes from `eval/results/report.md` (also in the README). If a number changes there, change it here.

## The problem
**Q: Isn't this just ordinary PDF fraud?**
No. Ordinary fraud edits what the human sees, so the human reviewer can catch it. TwoFace targets the gap: the page a human approves is honest, and only the text layer the AI agent reads is changed. Dual review doesn't help when the two reviewers read different things.

**Q: Would anyone actually do this?**
The hiding techniques are public (Split-View PDFs, arXiv 2606.15020; glyph remapping, IACR ePrint 2026/278; hidden text in resumes, USENIX Security 2026). In our benchmark, the rule-based demo agents without TwoFace took a harmful action on 87.5% (63 of 72) of the attack documents.

**Q: Why not just make the agent look at the image?**
Vision-only pipelines aren't exposed, and the README says so. But many document pipelines use text extraction, because it is cheap and exact. pypdf, the library behind LangChain's `PyPDFLoader`, is fooled by 7 of the 8 techniques. TwoFace lets them keep text extraction and adds a check against the page before the agent acts.

## The method
**Q: Why not OCR the whole page?**
OCR by itself misreads digits on honest documents, and it cannot show that anything was tampered with. TwoFace reads only the financial tokens, and treats a disagreement between the text layer and the pixels as the evidence.

**Q: How do you avoid false alarms?**
When OCR disagrees with the text layer, TwoFace reads the crop again in a few different ways before it calls a mismatch. OCR noise usually goes away on another read, and in our benchmark every attack was still blocked. Result: 1 of 31 false alarms on held-out real PDFs we never tuned on, and 4 of 110 on all harmless documents (all sent to review, none blocked). One of the four is a US government print with a job number in white ink, which an agent reads and no person can see. The held-out one is a test file with bad fonts: TwoFace can't read its page completely, and it never passes a page like that.

**Q: Why three layers?**
Ablation: Layer 1 alone gets 87.5% detection with 12.7% false alarms. Layers 1 and 2 together get 100% with 3.6%. A lying font leaves no structural trace, so only the pixels catch it. Layer 3 (a vision model) is an optional tiebreaker and was off for the benchmark.

**Q: Isn't 100% detection suspicious?**
It is 72 of 72 on attacks we generated ourselves, with a 95% confidence interval of about 95% to 100%. We also developed the engine with those same 72, so there is no held-out attack set yet. It is not a claim about every possible attack. The limits are listed in the README: if an attacker edits both the pixels and the text, the two faces agree.

## Engineering
**Q: Does it run under real conditions?**
It runs in Docker with 512 MB of memory. On every pull request, CI starts that container, sends it hostile uploads and a burst of requests on a cold start, and checks that it is not killed for memory. In our benchmark run the median was 1.8 s per page and peak memory was 286 MB, measured in that image on a GitHub Actions runner; two CI runs of the same code can differ by more than a second per page. Those two numbers are from the benchmark run, not from a hosted site.

**Q: Is the live demo real, and why does my upload take so long?**
The live site runs the same Docker image on Deployxa's free plan, with half a shared CPU. The three samples there show results that our engine stored when the image was built, and the page labels them "Stored result". A PDF you upload is checked live. On Dec 24 our three samples took 23 to 32 seconds as uploads there. The 1.8 s per page above is the benchmark on a GitHub Actions runner, not the live site.

**Q: What if a document is built to be expensive to check?**
One document gets a fixed amount of OCR: 600 Tesseract runs or 25 million pixels. Past that, the numbers that were not compared are marked and left out of the safe values, and the verdict is REVIEW (or BLOCK, if a number checked before the limit was already wrong), never PASS. Uploads are capped at 5 MB and 5 pages. In the Docker image each upload is also checked in a child process that is killed past 300 MB or 90 seconds, and the upload then gets a 422 that says why. What is left: uploads are checked one at a time, so a slow document can still make the next one wait, for up to those 90 seconds. A very heavy honest scan can hit those limits too; it then gets the same 422, not a verdict.

**Q: How do I use it?**
Python call, `@guard` decorator, REST endpoint, MCP tool (Claude Desktop / Claude Code), or the `python -m twoface` command line, whose exit code can gate a CI job.

## Honesty
**Q: What doesn't it do?**
Field recovery is 91.4%, not 100%. For 8 of 93 tampered fields (5 tiny-text, 3 off-page) we can show that a hidden value exists but do not get the visible one right: behind microscopic text OCR reads only a piece of the printed number (and that piece is what the report gives as the page's value, so a BLOCK always needs a person), and for text placed off the page nothing is printed where the hidden text sits. Those documents are still blocked. What it recognises today is US-style: amounts like $4,200.00, account and routing numbers written without gaps, and numeric dates like 11/24/2026. IBANs, account numbers written in groups, European number formats and written-out dates are not recognised yet, so they are not compared. Severely degraded scans get REVIEW where a key number can't be confirmed, but on a very low-resolution scan (72 DPI and below, in a check on honest synthetic scans) TwoFace can also misread a digit and block an honest document. We haven't yet run PhantomLint or Seenline head-to-head on our corpus.

**Q: What AI did you use?**
We built it with Claude Code (Anthropic), listed on the project page as the rules require. Two optional features can call the Gemini, OpenAI or Anthropic API when a provider is chosen and its key is set: the Layer 3 tiebreaker and an LLM mode for the demo agents. Both were off for every number here. All attack documents are synthetic. The real harmless PDFs are public test files, credited in `data/benign*/SOURCES.md`; some contain names and amounts that were already public there, and we don't redistribute them.
