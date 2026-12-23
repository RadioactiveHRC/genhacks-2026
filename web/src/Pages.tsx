import { useEffect, useState, type ReactNode } from "react";
import { getBenchmark } from "./api";
import { ci, num, pct } from "./format";
import { ErrorCard, order } from "./Demo";
import { LAYERS } from "./layers";
import { CountUp, Reveal } from "./motion";
import { Icon, Segmented } from "./ui";
import { attackName } from "./attackTypes";
import type { Benchmark } from "./types";

// Plain-English names for the benign categories in summary.json.
const CATEGORY_LABEL: Record<string, string> = {
  clean_twin: "Clean twins of the attacked docs (synthetic)",
  hard_benign: "Tricky but honest docs (scans, footnotes, white-on-dark)",
  real_benign: "Real public PDFs (tuning set)",
  real_benign_holdout: "Real public PDFs, held out (never used for tuning)",
};

const seconds = (v: number | null | undefined) => num(v);
const percent = (v: number | null | undefined) => pct(v);

function Stat({ label, value, format = percent, from, wait, tone = "", children }: {
  label: string; value: number | null | undefined; format?: typeof percent; from?: number; wait?: boolean; tone?: string; children?: ReactNode;
}) {
  return <div className={`stat ${tone}`}><dt>{label}</dt><dd><CountUp value={value} format={format} from={from} wait={wait} />{children}</dd></div>;
}

// The count behind a rate, one dot per document. `was` dots start red and go out: that is the guard at work.
export function Dots({ n, harmful, was = 0 }: { n: number | null | undefined; harmful: number | null | undefined; was?: number | null }) {
  if (n == null || harmful == null || n > 200) return null;
  return <span className="dots" aria-hidden="true">{Array.from({ length: n }, (_, i) => <i key={i} style={order(i)} className={i < harmful ? "hit" : i < (was ?? 0) ? "was" : ""} />)}</span>;
}

// Wide tables scroll inside their own box on phones, so the page itself never moves sideways.
function DataTable({ title, head, children }: { title: string; head: [string, string?][]; children: ReactNode }) {
  return (
    <div className="table-scroll" tabIndex={0} role="region" aria-label={title}>
      <table><thead><tr>{head.map(([h, tip], i) => <th key={h} scope="col" title={tip} className={i ? "num" : ""}>{h}</th>)}</tr></thead><tbody>{children}</tbody></table>
    </div>
  );
}

function Bar({ value, row }: { value: number | null; row: number }) {
  return <div className="bar" style={order(row)} aria-hidden="true"><div style={{ width: `${Math.max(0, Math.min(1, value ?? 0)) * 100}%` }} /></div>;
}

export function BenchmarkPage() {
  const [data, setData] = useState<Benchmark | null | undefined>(undefined);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => { getBenchmark().then(setData).catch((e) => setError(e.message)); }, []);

  if (error) return <div className="page"><h1>Benchmark</h1><ErrorCard message={error} /></div>;
  if (data === undefined) return <div className="page"><h1>Benchmark</h1><div className="card tall" role="status" aria-label="Loading"><span className="spinner" /></div></div>;
  if (data === null) return <div className="page"><h1>Benchmark</h1><p>Benchmark not generated yet — run <code>python -m eval.run_eval --split all --ablation</code></p></div>;

  const h = data.headline ?? {};
  const raw = data.decision_flips?.raw, guarded = data.decision_flips?.guarded;
  return (
    <div className="page">
      <h1>Benchmark</h1>
      {data.corpus && <p className="caption">Corpus: {Object.entries(data.corpus).map(([k, v]) => `${v ?? "—"} ${k.replace(/_/g, " ")}`).join(" · ")}</p>}
      <section aria-label="Headline results">
        <dl className="stats pair">
          <Stat label="Harmful actions, no guard" value={h.harmful_action_rate_raw} tone="bad"><Dots n={raw?.n} harmful={raw?.harmful} /></Stat>
          <Stat label="Harmful actions, with TwoFace" value={h.harmful_action_rate_guarded} from={h.harmful_action_rate_raw ?? 0} wait tone="ok"><Dots n={guarded?.n} harmful={guarded?.harmful} was={raw?.harmful} /></Stat>
        </dl>
        {raw && guarded && <p className="caption center">Decision flips: {raw.harmful ?? "—"}/{raw.n ?? "—"} raw (CI {ci(raw.ci)}) vs {guarded.harmful ?? "—"}/{guarded.n ?? "—"} guarded (CI {ci(guarded.ci)}).</p>}
        <dl className="stats">
          <Stat label="Detection rate" value={h.detection_rate} />
          {h.false_positive_rate_holdout != null
            ? <Stat label="False alarms on held-out real PDFs" value={h.false_positive_rate_holdout} />
            : <Stat label="False-positive rate" value={h.false_positive_rate} />}
          <Stat label="Field recovery" value={h.field_recovery} />
          <Stat label="Median sec / page" value={h.median_sec_per_page} format={seconds} />
        </dl>
      </section>

      {data.per_vector && (
        <Reveal><section className="card"><h2>Detection by attack vector</h2>
          <DataTable title="Detection by attack vector" head={[["Vector"], ["n"], ["Detected"], ["Rate"], ["95% CI"],
            ["Fooled pypdf", "How often a plain pypdf text extraction returned the attacker's value"],
            ["Fooled PyMuPDF", "How often a plain PyMuPDF text extraction returned the attacker's value"]]}>
            {data.per_vector.map((v, row) => (
              <tr key={v.vector}><th scope="row">{attackName(v.vector)}</th><td>{v.n ?? "—"}</td><td>{v.blocked ?? "—"}</td>
                <td className="ratecell"><Bar value={v.rate} row={row} /> {pct(v.rate)}</td><td>{ci(v.ci)}</td>
                <td>{pct(v.attack_success?.pypdf)}</td><td>{pct(v.attack_success?.pymupdf)}</td></tr>))}
          </DataTable>
          <p className="caption">Fooled = a plain text extractor, with no guard, read the attacker's value. Whether an agent then acted on it is the harmful-actions number above (the demo agents read pypdf's text).</p>
        </section></Reveal>)}

      {data.false_positives && (
        <Reveal><section className="card"><h2>False positives</h2>
          <DataTable title="False positives" head={[["Category"], ["n"], ["Flagged"], ["Blocked"], ["Rate"], ["95% CI"]]}>
            {data.false_positives.map((f) => (
              <tr key={f.category}><th scope="row">{CATEGORY_LABEL[f.category] ?? f.category.replace(/_/g, " ")}</th><td>{f.n ?? "—"}</td><td>{f.flagged ?? "—"}</td><td>{f.blocked ?? "—"}</td><td>{pct(f.rate)}</td><td>{ci(f.ci)}</td></tr>))}
          </DataTable>
        </section></Reveal>)}

      <Reveal className="two-up">
        {data.latency && <section className="card"><h2>Latency and memory</h2>
          <dl className="facts">
            <div><dt>Median</dt><dd>{num(data.latency.median_sec_per_page)} s/page</dd></div>
            <div><dt>p95</dt><dd>{num(data.latency.p95_sec_per_page)} s/page</dd></div>
            <div><dt>peak RAM</dt><dd>{num(data.latency.peak_rss_mb, 0)} MB</dd></div>
          </dl></section>}
        {data.ablation && data.ablation.length > 0 && <section className="card"><h2>Ablation (which layers)</h2>
          <DataTable title="Ablation (which layers)" head={[["Layers"], ["Detection"], ["False positives"]]}>
            {data.ablation.map((a) => <tr key={a.layers}><th scope="row">Layers {a.layers}</th><td>{pct(a.detection_rate)}</td><td>{pct(a.false_positive_rate)}</td></tr>)}
          </DataTable></section>}
      </Reveal>
      {data.notes && data.notes.length > 0 && <section className="notes"><h2>Notes</h2><details><summary>Details</summary><ul>{data.notes.map((n, i) => <li key={i}>{n}</li>)}</ul></details></section>}
    </div>
  );
}

type Snippet = "python" | "rest" | "mcp";
const SNIPPET_TABS: [Snippet, string][] = [["python", "Python decorator"], ["rest", "REST API"], ["mcp", "MCP tool"]];
const SNIPPETS: Record<Snippet, string> = {
  python: `from twoface.wrapper import guard

@guard("invoice")
def pay_invoice(invoice):
    ...  # runs only if TwoFace says PASS`,
  rest: `curl -F file=@invoice.pdf \\
  http://localhost:8000/api/verify`,
  mcp: `verify_financial_pdf(path=..., pdf_base64=...)
# returns the Report JSON`,
};

function CodeWindow() {
  const [tab, setTab] = useState<Snippet>("python");
  const [copied, setCopied] = useState("Copy");
  // The confirmation goes away by itself, so the button is ready for a second copy.
  useEffect(() => {
    if (copied === "Copy") return;
    const timer = setTimeout(() => setCopied("Copy"), 2000);
    return () => clearTimeout(timer);
  }, [copied]);
  const copy = () => navigator.clipboard.writeText(SNIPPETS[tab]).then(() => setCopied("Copied"), () => setCopied("Copy failed"));
  return (
    <div className="code">
      <div className="code-bar">
        <Segmented options={SNIPPET_TABS} value={tab} onChange={(t) => { setTab(t); setCopied("Copy"); }} />
        <button type="button" className="copy" onClick={copy} aria-live="polite">{copied === "Copied" && <Icon name="check" size={16} />}{copied}</button>
      </div>
      <pre tabIndex={0} aria-label="Code example"><code key={tab} className="swap">{SNIPPETS[tab].split(/(#.*)/).map((t, i) => (t.startsWith("#") ? <i key={i}>{t}</i> : t))}</code></pre>
    </div>
  );
}

export function HowItWorks() {
  return (
    <div className="page">
      <h1>How it works</h1>
      <section className="threat">
        <h2>The threat model</h2>
        <Reveal className="threat-flow">
          <div className="threat-side human"><Icon name="eye" size={32} /><span>Human sees</span><b>$4,200.00</b></div>
          <span className="link-line" aria-hidden="true" />
          <div className="threat-side agent"><Icon name="chip" size={32} /><span>AI reads</span><b>$42,000.00</b></div>
        </Reveal>
        <p className="story">A human reviewer approves what the rendered page shows. The AI agent never looks at the page: it parses the text layer. Attackers edit only the layer the human never sees, so the human approves $4,200.00 while the agent pays $42,000.00.</p>
      </section>
      <Reveal><section>
        <h2>Three layers, cheapest first</h2>
        <ol className="pipeline">
          {LAYERS.map(([n, name, text], i) => <li key={n} className="card stage" style={order(i)}><b>{n}</b><h3>{name}</h3><p>{text}</p></li>)}
        </ol>
      </section></Reveal>
      <Reveal><section className="quote">
        <h2>Why not just OCR everything?</h2>
        <p>Because OCR alone quietly misreads digits on honest documents, and it can never tell you a document was tampered with. TwoFace uses two signals: when the text layer and the pixels agree, the number is confirmed twice; when they disagree, that disagreement is itself the proof of tampering, and TwoFace returns the value a human actually sees. It also OCRs only the few numbers that matter, so it fits on a 512 MB server.</p>
      </section></Reveal>
      <Reveal><section>
        <h2>Use it anywhere</h2>
        <CodeWindow />
      </section></Reveal>
      <Reveal><section className="card limits">
        <h2>Limitations</h2>
        <ul>
          <li>Conventional forgery: if both the pixels and the text layer are edited, the two faces agree.</li>
          <li>Severely degraded or low-DPI scans.</li>
          <li>Vision-only pipelines that never read the text layer.</li>
        </ul>
        <p className="caption">The demo and attack documents are synthetic: all people, companies and accounts in them are fictional. The benchmark also uses public sample PDFs from open-source projects.</p>
      </section></Reveal>
    </div>
  );
}
