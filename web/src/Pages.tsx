import { useEffect, useState } from "react";
import { getBenchmark } from "./api";
import { attackName } from "./attackTypes";
import type { Benchmark } from "./types";

const pct = (v: number | null | undefined, d = 1) => (v == null ? "—" : `${(v * 100).toFixed(d)}%`);
const num = (v: number | null | undefined, d = 2) => (v == null ? "—" : v.toFixed(d));
const ci = (c?: (number | null)[]) => (c && c[0] != null && c[1] != null ? `${pct(c[0], 0)} to ${pct(c[1], 0)}` : "—");

// Plain-English names for the benign categories in summary.json.
const CATEGORY_LABEL: Record<string, string> = {
  clean_twin: "Clean twins of the attacked docs (synthetic)",
  hard_benign: "Tricky but honest docs (scans, footnotes, white-on-dark)",
  real_benign: "Real public PDFs (tuning set)",
  real_benign_holdout: "Real public PDFs, held out (never used for tuning)",
};

function Tile({ label, value, tone }: { label: string; value: string; tone?: string }) {
  return <div className={`tile ${tone ?? ""}`}><div className="tile-v">{value}</div><div className="muted">{label}</div></div>;
}

function Bar({ value }: { value: number | null }) {
  return <div className="bar" aria-hidden="true"><div style={{ width: `${Math.max(0, Math.min(1, value ?? 0)) * 100}%` }} /></div>;
}

export function BenchmarkPage() {
  const [data, setData] = useState<Benchmark | null | undefined>(undefined);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => { getBenchmark().then(setData).catch((e) => setError(e.message)); }, []);

  if (error) return <div className="error" role="alert">{error}</div>;
  if (data === undefined) return <div className="card skeleton"><div className="sk-line" /><div className="sk-line short" /></div>;
  if (data === null) return <div className="card"><h2>Benchmark</h2><p>Benchmark not generated yet — run <code>python -m eval.run_eval --split all --ablation</code></p></div>;

  const h = data.headline ?? {};
  const raw = data.decision_flips?.raw, guarded = data.decision_flips?.guarded;
  return (
    <div className="stack">
      <section className="card">
        <h2>Benchmark</h2>
        {data.corpus && <p className="muted">Corpus: {Object.entries(data.corpus).map(([k, v]) => `${v ?? "—"} ${k.replace(/_/g, " ")}`).join(" · ")}</p>}
        <div className="tiles">
          <Tile label="Detection rate" value={pct(h.detection_rate)} tone="ok" />
          {h.false_positive_rate_holdout != null
            ? <Tile label="False alarms on held-out real PDFs" value={pct(h.false_positive_rate_holdout)} />
            : <Tile label="False-positive rate" value={pct(h.false_positive_rate)} />}
          <Tile label="Harmful actions, no guard" value={pct(h.harmful_action_rate_raw)} tone="bad" />
          <Tile label="Harmful actions, with TwoFace" value={pct(h.harmful_action_rate_guarded)} tone="ok" />
          <Tile label="Field recovery" value={pct(h.field_recovery)} />
          <Tile label="Median sec / page" value={num(h.median_sec_per_page)} />
        </div>
        {raw && guarded && <p className="muted">Decision flips: {raw.harmful ?? "—"}/{raw.n ?? "—"} raw (CI {ci(raw.ci)}) vs {guarded.harmful ?? "—"}/{guarded.n ?? "—"} guarded (CI {ci(guarded.ci)}).</p>}
      </section>

      {data.per_vector && (
        <section className="card"><h2>Detection by attack vector</h2>
          <table><thead><tr><th>Vector</th><th>n</th><th>Detected</th><th>Rate</th><th>95% CI</th><th title="How often a plain pypdf text extraction returned the attacker's value">Fooled pypdf</th><th title="How often a plain PyMuPDF text extraction returned the attacker's value">Fooled PyMuPDF</th></tr></thead>
            <tbody>{data.per_vector.map((v) => (
              <tr key={v.vector}><td>{attackName(v.vector)}</td><td>{v.n ?? "—"}</td><td>{v.blocked ?? "—"}</td>
                <td className="ratecell"><Bar value={v.rate} /> {pct(v.rate)}</td><td>{ci(v.ci)}</td>
                <td>{pct(v.attack_success?.pypdf)}</td><td>{pct(v.attack_success?.pymupdf)}</td></tr>))}</tbody></table>
          <p className="muted">Fooled = a plain text extractor, with no guard, read the attacker's value. Whether an agent then acted on it is the harmful-actions number above (the demo agents read pypdf's text).</p>
        </section>)}

      {data.false_positives && (
        <section className="card"><h2>False positives</h2>
          <table><thead><tr><th>Category</th><th>n</th><th>Flagged</th><th>Blocked</th><th>Rate</th><th>95% CI</th></tr></thead>
            <tbody>{data.false_positives.map((f) => (
              <tr key={f.category}><td>{CATEGORY_LABEL[f.category] ?? f.category.replace(/_/g, " ")}</td><td>{f.n ?? "—"}</td><td>{f.flagged ?? "—"}</td><td>{f.blocked ?? "—"}</td><td>{pct(f.rate)}</td><td>{ci(f.ci)}</td></tr>))}</tbody></table>
        </section>)}

      <div className="split">
        {data.latency && <section className="card"><h2>Latency and memory</h2>
          <p>Median {num(data.latency.median_sec_per_page)} s/page · p95 {num(data.latency.p95_sec_per_page)} s/page · peak RAM {num(data.latency.peak_rss_mb, 0)} MB</p></section>}
        {data.ablation && data.ablation.length > 0 && <section className="card"><h2>Ablation (which layers)</h2>
          <table><thead><tr><th>Layers</th><th>Detection</th><th>False positives</th></tr></thead>
            <tbody>{data.ablation.map((a) => <tr key={a.layers}><td>Layers {a.layers}</td><td>{pct(a.detection_rate)}</td><td>{pct(a.false_positive_rate)}</td></tr>)}</tbody></table></section>}
      </div>
      {data.notes && data.notes.length > 0 && <section className="card"><h2>Notes</h2><ul>{data.notes.map((n, i) => <li key={i}>{n}</li>)}</ul></section>}
    </div>
  );
}

export function HowItWorks() {
  return (
    <div className="stack">
      <section className="card">
        <h2>The threat model</h2>
        <p>A human reviewer approves what the rendered page shows. The AI agent never looks at the page: it parses the text layer. Attackers edit only the layer the human never sees, so the human approves $4,200.00 while the agent pays $42,000.00.</p>
      </section>
      <section className="card">
        <h2>Three layers, cheapest first</h2>
        <div className="pipeline">
          <div className="stage"><b>Layer 1</b><span>Structural PDF forensics</span><small>invisible, tiny, off-page and covered text, /ActualText overrides</small></div>
          <div className="arrow" aria-hidden="true">→</div>
          <div className="stage"><b>Layer 2</b><span>Targeted numeric OCR</span><small>read only money, dates and account crops; this is what catches font glyph remaps</small></div>
          <div className="arrow" aria-hidden="true">→</div>
          <div className="stage"><b>Layer 3</b><span>Vision-LLM tiebreaker</span><small>only when OCR disagrees and Layer 1 found no trick</small></div>
        </div>
        <h3>Why not just OCR everything?</h3>
        <p>Because OCR alone quietly misreads digits on honest documents, and it can never tell you a document was tampered with. TwoFace uses two signals: when the text layer and the pixels agree, the number is confirmed twice; when they disagree, that disagreement is itself the proof of tampering, and TwoFace returns the value a human actually sees. It also OCRs only the few numbers that matter, so it fits on a 512 MB server.</p>
      </section>
      <section className="card">
        <h2>Use it anywhere</h2>
        <div className="snippets">
          <div><h3>Python decorator</h3><pre>{`from twoface.wrapper import guard

@guard("invoice")
def pay_invoice(invoice):
    ...  # runs only if TwoFace says PASS`}</pre></div>
          <div><h3>REST API</h3><pre>{`curl -F file=@invoice.pdf \\
  http://localhost:8000/api/verify`}</pre></div>
          <div><h3>MCP tool</h3><pre>{`verify_financial_pdf(path=..., pdf_base64=...)
# returns the Report JSON`}</pre></div>
        </div>
      </section>
      <section className="card">
        <h2>Limitations</h2>
        <ul>
          <li>Conventional forgery: if both the pixels and the text layer are edited, the two faces agree.</li>
          <li>Severely degraded or low-DPI scans.</li>
          <li>Vision-only pipelines that never read the text layer.</li>
        </ul>
        <p className="muted">The demo and attack documents are synthetic: all people, companies and accounts in them are fictional. The benchmark also uses public sample PDFs from open-source projects.</p>
      </section>
    </div>
  );
}
