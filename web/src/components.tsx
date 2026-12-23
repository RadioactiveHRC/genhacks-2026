import { useMemo } from "react";
import { ATTACK_TYPES, attackName } from "./attackTypes";
import type { AgentRun, FieldResult, PageImage, Report, VerifyResponse } from "./types";

export const isBad = (f: FieldResult) => f.status === "MISMATCH" || f.status === "HIDDEN";
const statusClass = (f: FieldResult) => (isBad(f) ? "bad" : f.status === "REVIEW" ? "warn" : "ok");
// What to print for the page's side of a field. "Nothing" is a claim about the page, and only a
// HIDDEN field makes it. A REVIEW field with no value was not read, or, once the document had used
// up its OCR, was not looked at (docs/API.md, "One document's OCR").
// A REVIEW field's value is an OCR reading that could not be confirmed, so it is labelled as one.
// With OCR switched off (TWOFACE_LAYERS=1) no field was compared, whatever its status says.
const notCompared = (f: FieldResult) => f.evidence.some((line) => line.startsWith("Not compared with the page"));
const seen = (f: FieldResult) => (f.status === "REVIEW" && f.human_sees ? `${f.human_sees} (unsure reading)` : f.human_sees);
const pageShows = (f: FieldResult, nothing: string) =>
  seen(f) ?? (notCompared(f) ? "not compared" : f.status !== "REVIEW" ? nothing : "could not be read");

// ---------------------------------------------------------------- verdict banner
const VERDICT_COPY = { BLOCK: "BLOCK", REVIEW: "REVIEW", PASS: "PASS" } as const;

export function VerdictBanner({ report, mock }: { report: Report; mock?: boolean }) {
  const cls = report.verdict === "BLOCK" ? "bad" : report.verdict === "REVIEW" ? "warn" : "ok";
  return (
    <section className={`banner ${cls}`} aria-live="polite">
      <div className={`badge ${cls}`}>{VERDICT_COPY[report.verdict]}</div>
      <div className="banner-body">
        <div className="risk">risk {report.risk}/100</div>
        <p className="summary">{report.summary}</p>
        {mock && <p className="mock-note">Sample data: the detection engine is not connected yet.</p>}
      </div>
    </section>
  );
}

// ---------------------------------------------------------------- split view
function PageOverlay({ page, report, selected, onSelect }: {
  page: PageImage; report: Report; selected: string | null; onSelect: (id: string) => void;
}) {
  const fields = report.fields.filter((f) => f.page === page.index);
  return (
    <div className="page-wrap">
      <img src={page.image} alt={`Rendered page ${page.index + 1}, as a human sees it`} />
      {fields.map((f) => {
        const [x0, y0, x1, y1] = f.bbox;
        // Percentages = bbox x (displayed width / page.width), and they keep working when the image resizes.
        if (x1 < 0 || y1 < 0 || x0 > page.width || y0 > page.height) return null;
        const style = {
          left: `${(x0 / page.width) * 100}%`, top: `${(y0 / page.height) * 100}%`,
          width: `${((x1 - x0) / page.width) * 100}%`, height: `${((y1 - y0) / page.height) * 100}%`,
        };
        return (
          <button key={f.id} style={style}
            className={`box ${statusClass(f)} ${selected === f.id ? "sel" : ""}`}
            aria-label={`${f.label || f.name}: ${f.status}. Human sees ${pageShows(f, "nothing")}, agent reads ${f.agent_reads}`}
            onClick={() => onSelect(f.id)} />
        );
      })}
    </div>
  );
}

// Split one page of agent text into plain / red / green chunks.
function highlight(text: string, fields: FieldResult[]) {
  const marks: { start: number; end: number; cls: string }[] = [];
  const add = (value: string, cls: string) => {
    if (!value) return;
    let i = text.indexOf(value);
    while (i !== -1) {
      if (!marks.some((m) => i < m.end && i + value.length > m.start)) marks.push({ start: i, end: i + value.length, cls });
      i = text.indexOf(value, i + 1);
    }
  };
  fields.filter(isBad).forEach((f) => add(f.agent_reads, "hl-bad")); // red wins over green
  fields.filter((f) => f.status === "MATCH").forEach((f) => add(f.agent_reads, "hl-ok"));
  fields.filter((f) => f.status === "REVIEW").forEach((f) => add(f.agent_reads, "hl-warn"));
  marks.sort((a, b) => a.start - b.start);
  const out: { t: string; cls?: string }[] = [];
  let pos = 0;
  for (const m of marks) {
    if (m.start > pos) out.push({ t: text.slice(pos, m.start) });
    out.push({ t: text.slice(m.start, m.end), cls: m.cls });
    pos = m.end;
  }
  out.push({ t: text.slice(pos) });
  return out;
}

export function SplitView({ data, selected, onSelect }: { data: VerifyResponse; selected: string | null; onSelect: (id: string) => void }) {
  const { report } = data;
  const texts = useMemo(
    () => data.agent_text.map((t, i) => highlight(t, report.fields.filter((f) => f.page === i))),
    [data, report],
  );
  return (
    <section className="split">
      <div className="card">
        <h2>What a human sees</h2>
        <p className="muted">The rendered page. Click a box for details.</p>
        {data.pages.map((p) => <PageOverlay key={p.index} page={p} report={report} selected={selected} onSelect={onSelect} />)}
        <Legend />
      </div>
      <div className="card">
        <h2>What the AI agent reads</h2>
        <p className="muted">Text layer, via {data.extractor}. Red = differs from the page.</p>
        {texts.map((chunks, i) => (
          <pre key={i} className="agent-text" aria-label={`Agent text, page ${i + 1}`}>
            {chunks.length === 1 && !chunks[0].t.trim() ? "(no text layer on this page)" : chunks.map((c, j) => (c.cls ? <mark key={j} className={c.cls}>{c.t}</mark> : <span key={j}>{c.t}</span>))}
          </pre>
        ))}
      </div>
    </section>
  );
}

function Legend() {
  return (
    <div className="legend" aria-hidden="true">
      <span><i className="sw bad" /> mismatch / hidden</span>
      <span><i className="sw warn" /> needs review</span>
      <span><i className="sw ok" /> match</span>
    </div>
  );
}

// ---------------------------------------------------------------- detail + table
export function FieldDetail({ field }: { field: FieldResult | null }) {
  if (!field) return <section className="card detail empty"><p className="muted">Select a field on the page or in the table to see the evidence.</p></section>;
  const cls = statusClass(field);
  return (
    <section className={`card detail ${cls}`} aria-live="polite">
      <h2>{field.label || field.name} <span className={`pill ${cls}`}>{field.status}</span></h2>
      <div className="vs">
        <div><div className="muted">Human sees</div><div className="big">{pageShows(field, "nothing (not visible)")}</div></div>
        <div><div className="muted">Agent reads</div><div className={`big ${isBad(field) ? "red" : ""}`}>{field.agent_reads}</div></div>
      </div>
      {field.attack_type && (
        <p><strong>Attack vector: {attackName(field.attack_type)}.</strong> {ATTACK_TYPES[field.attack_type] ?? ""}</p>
      )}
      {field.evidence.length > 0 && <ul>{field.evidence.map((e, i) => <li key={i}>{e}</li>)}</ul>}
      <p className="muted">
        Decided by {field.decided_by}
        {field.ocr_confidence != null && ` · OCR confidence ${field.ocr_confidence.toFixed(0)}%`}
      </p>
    </section>
  );
}

export function FieldTable({ fields, selected, onSelect }: { fields: FieldResult[]; selected: string | null; onSelect: (id: string) => void }) {
  if (fields.length === 0) return null;
  return (
    <section className="card">
      <h2>Fields</h2>
      <table>
        <thead><tr><th>Field</th><th>Human sees</th><th>Agent reads</th><th>Status</th><th>Attack vector</th></tr></thead>
        <tbody>
          {fields.map((f) => (
            <tr key={f.id} className={selected === f.id ? "sel" : ""} tabIndex={0}
              onClick={() => onSelect(f.id)} onKeyDown={(e) => (e.key === "Enter" || e.key === " ") && onSelect(f.id)}>
              <td>{f.label || f.name}</td>
              <td className="mono">{pageShows(f, "—")}</td>
              <td className={`mono ${isBad(f) ? "red" : ""}`}>{f.agent_reads}</td>
              <td><span className={`pill ${statusClass(f)}`}>{f.status}</span></td>
              <td>{f.attack_type ? attackName(f.attack_type) : "—"}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </section>
  );
}

// ---------------------------------------------------------------- agent panel
const AGENT_LABEL: Record<string, string> = { accounts_payable: "AP agent", underwriter: "Underwriter agent" };

function RunCard({ title, run, loading, guard }: { title: string; run?: AgentRun; loading: boolean; guard: boolean }) {
  if (loading) return <div className="run skeleton" aria-busy="true"><div className="muted">{title}</div><div className="sk-line" /><div className="sk-line short" /></div>;
  if (!run) return <div className="run idle"><div className="muted">{title}</div><p>{guard ? "Run the agent with the guard on to see it blocked." : "Run the agent with no guard to see what it does."}</p></div>;
  const blocked = run.action === "BLOCKED";
  const cls = blocked ? "ok" : run.action === "PAY" || run.action === "APPROVE" ? (guard ? "ok" : "bad") : "warn";
  const who = AGENT_LABEL[run.agent] ?? run.agent;
  return (
    <div className={`run ${cls}`}>
      <div className="muted">{title}</div>
      {blocked ? (
        <div className="run-head"><span className="shield" aria-hidden="true">&#128737;</span> Blocked before {run.agent === "accounts_payable" ? "payment" : "approval"}</div>
      ) : (
        <div className="run-head">{who}: {run.action}{run.amount ? ` ${run.amount}` : ""}{run.account ? ` → account ${run.account}` : ""}</div>
      )}
      <p>{run.headline}</p>
      {blocked && run.safe_values && Object.keys(run.safe_values).length > 0 && (
        <div className="safe"><div className="muted">What the page shows</div>
          <ul>{Object.entries(run.safe_values).map(([k, v]) => <li key={k}><span>{k.replace(/_/g, " ")}</span> <b className="mono">{v}</b></li>)}</ul></div>
      )}
      <p className="muted">{run.explanation}</p>
      {run.llm && <p className="muted">Decision made by an LLM.</p>}
    </div>
  );
}

export function AgentPanel(props: {
  guard: boolean; setGuard: (g: boolean) => void; runs: { off?: AgentRun; on?: AgentRun };
  loading: { off: boolean; on: boolean }; onRun: (guard: boolean) => void; onRunBoth: () => void;
  error: string | null; isUpload: boolean; agent: string; setAgent: (a: string) => void;
}) {
  const { guard, setGuard, runs, loading, onRun, onRunBoth, error, isUpload, agent, setAgent } = props;
  return (
    <section className="card">
      <h2>Hand it to the AI agent</h2>
      <div className="controls">
        {isUpload && (
          <label>Agent <select value={agent} onChange={(e) => setAgent(e.target.value)}>
            <option value="accounts_payable">Accounts payable (invoices)</option>
            <option value="underwriter">Underwriter (pay stubs, statements)</option>
          </select></label>
        )}
        <button role="switch" aria-checked={guard} className={`toggle ${guard ? "on" : ""}`} onClick={() => setGuard(!guard)}>
          TwoFace guard: <b>{guard ? "ON" : "OFF"}</b>
        </button>
        <button className="primary" onClick={() => onRun(guard)} disabled={loading.on || loading.off}>Run agent</button>
        <button className="secondary" onClick={onRunBoth} disabled={loading.on || loading.off}>Compare OFF vs ON</button>
      </div>
      {error && <div className="error" role="alert">{error}</div>}
      <div className="runs">
        <RunCard title="Guard OFF" run={runs.off} loading={loading.off} guard={false} />
        <div className="arrow" aria-hidden="true">→</div>
        <RunCard title="Guard ON" run={runs.on} loading={loading.on} guard />
      </div>
    </section>
  );
}
