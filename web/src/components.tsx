import { useCallback, useEffect, useMemo, useRef, useState, type CSSProperties } from "react";
import { ATTACK_TYPES, attackName } from "./attackTypes";
import { ErrorCard, order } from "./Demo";
import type { AgentRun, FieldResult, PageImage, Report, VerifyResponse } from "./types";
import { Icon, Segmented } from "./ui";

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
const VERDICT = {
  BLOCK: { cls: "bad", icon: "cross" }, REVIEW: { cls: "warn", icon: "question" }, PASS: { cls: "ok", icon: "check" },
} as const;
const LAYER_NAME: Record<string, string> = {
  layer1: "Layer 1: Structural PDF forensics", layer2: "Layer 2: Targeted numeric OCR", layer3: "Layer 3: Vision-LLM tiebreaker",
  fallback: "Layer 2: Targeted numeric OCR", // reconcile.py's "fallback" is OCR re-reads agreeing with each other
};
const names = (layers: string[]) => [...new Set(layers.map((l) => LAYER_NAME[l] ?? l))].join(" + ");

function layerLine({ verdict, fields, layers_used }: Report) {
  const caught = names(fields.filter(isBad).map((f) => f.decided_by));
  if (verdict === "BLOCK" && caught) return `Caught by ${caught}`;
  return layers_used.length > 0 ? `Checked by ${names(layers_used)}` : null;
}

export function VerdictBanner({ report, mock, stored }: { report: Report; mock?: boolean; stored?: boolean }) {
  const { cls, icon } = VERDICT[report.verdict];
  const layer = layerLine(report);
  return (
    <section className="verdict" aria-live="polite">
      <h2 className={`badge ${cls}`}><Icon name={icon} size={36} />{report.verdict}</h2>
      {layer && <p className={`caught ${cls}`}>{layer}</p>}
      <p className="summary">{report.summary}</p>
      <div className="risk"><div className="risk-track" aria-hidden="true"><i className={cls} style={{ "--risk": report.risk / 100 } as CSSProperties} /></div><p className="caption">risk {report.risk}/100</p></div>
      {mock && <p className="caption">Sample data: the detection engine is not connected yet.</p>}
      {stored && <p className="caption">Stored result: our engine checked this sample when the site was built. A PDF you upload is checked live, which takes longer on a small server.</p>}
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
      {fields.map((f, i) => {
        const [x0, y0, x1, y1] = f.bbox;
        // Percentages = bbox x (displayed width / page.width), and they keep working when the image resizes.
        if (x1 < 0 || y1 < 0 || x0 > page.width || y0 > page.height) return null;
        const style = {
          left: `${(x0 / page.width) * 100}%`, top: `${(y0 / page.height) * 100}%`,
          width: `${((x1 - x0) / page.width) * 100}%`, height: `${((y1 - y0) / page.height) * 100}%`, ...order(isBad(f) ? 0 : Math.min(i, 12)), // the changed values light up first
        };
        return (
          <button key={f.id} type="button" style={style} data-box={f.id}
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
  const marks: { start: number; end: number; cls: string; id: string }[] = [];
  const add = ({ agent_reads: value, id }: FieldResult, cls: string) => {
    if (!value) return;
    let i = text.indexOf(value);
    while (i !== -1) {
      if (!marks.some((m) => i < m.end && i + value.length > m.start)) marks.push({ start: i, end: i + value.length, cls, id });
      i = text.indexOf(value, i + 1);
    }
  };
  fields.filter(isBad).forEach((f) => add(f, "hl-bad")); // red wins over green
  fields.filter((f) => f.status === "MATCH").forEach((f) => add(f, "hl-ok"));
  fields.filter((f) => f.status === "REVIEW").forEach((f) => add(f, "hl-warn"));
  marks.sort((a, b) => a.start - b.start);
  const out: { t: string; cls?: string; id?: string }[] = [];
  let pos = 0;
  for (const m of marks) {
    if (m.start > pos) out.push({ t: text.slice(pos, m.start) });
    out.push({ t: text.slice(m.start, m.end), cls: m.cls, id: m.id });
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
  const bad = useMemo(() => report.fields.filter(isBad).map((f) => f.id), [report]);
  const [face, setFace] = useState<"page" | "text">("page"); // phones show one face at a time
  const [switched, setSwitched] = useState(false);
  const faces = useRef<HTMLDivElement>(null);
  const [lines, setLines] = useState<{ id: string; d: string; x: number; y: number }[]>([]);

  // Join each changed value on the page to the same field in the agent's text. The end points are
  // measured from the screen, because the text wraps differently at every width.
  const measure = useCallback(() => {
    const root = faces.current;
    if (!root) return;
    const o = root.getBoundingClientRect();
    setLines(bad.flatMap((id) => {
      const box = root.querySelector(`[data-box="${CSS.escape(id)}"]`)?.getBoundingClientRect();
      const mark = root.querySelector(`[data-mark="${CSS.escape(id)}"]`);
      const text = mark?.closest("pre")?.getBoundingClientRect();
      if (!box?.width || !mark || !text?.width) return []; // nothing drawn on the page, or a hidden face
      const m = mark.getClientRects()[0];
      const [x0, y0, x, y] = [box.right - o.left + 3, (box.top + box.bottom) / 2 - o.top, text.left - o.left + 16, (m.top + m.bottom) / 2 - o.top];
      const mid = (x0 + x) / 2;
      return [{ id, x, y, d: `M${x0} ${y0}C${mid} ${y0} ${mid} ${y} ${x} ${y}` }];
    }));
  }, [bad]);
  useEffect(() => {
    const watcher = new ResizeObserver(measure); // also fires once at the start, and when the page image loads
    watcher.observe(faces.current!);
    return () => watcher.disconnect();
  }, [measure]);

  return (
    <section>
      <div className="face-switch"><Segmented options={[["page", "What you see"], ["text", "What your AI reads"]]} value={face} onChange={(f) => { setFace(f); setSwitched(true); }} /></div>
      <div className={`faces show-${face} ${switched ? "switched" : ""}`} ref={faces}
        onAnimationEnd={(e) => { if ((e.target as Element).classList.contains("face")) measure(); /* they slid in: the ends moved */ }}>
        <div className="face face-page">
          <h3><Icon name="eye" /> What you see</h3>
          <p className="caption">The rendered page. Click a box for details.</p>
          {data.pages.map((p) => <PageOverlay key={p.index} page={p} report={report} selected={selected} onSelect={onSelect} />)}
          <Legend />
        </div>
        <div className="face face-text">
          <h3><Icon name="chip" /> What your AI reads</h3>
          <p className="caption">Text layer, via {data.extractor}. Red = differs from the page.</p>
          {texts.map((chunks, i) => (
            <pre key={i} className="agent-text" aria-label={`Agent text, page ${i + 1}`}>
              {chunks.length === 1 && !chunks[0].t.trim() ? "(no text layer on this page)" : chunks.map((c, j) => (c.cls ? <mark key={j} data-mark={c.id} className={c.cls}>{c.t}</mark> : <span key={j}>{c.t}</span>))}
            </pre>
          ))}
        </div>
        <svg className="links" aria-hidden="true">
          {lines.map((l, i) => <g key={l.id} style={order(Math.min(i, 6))} className={selected === l.id ? "sel" : ""}><path d={l.d} pathLength={1} /><circle cx={l.x} cy={l.y} r={4} /></g>)}
        </svg>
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
  if (!field) return <section className="card detail"><p className="caption">Select a field on the page or in the table to see the evidence.</p></section>;
  const cls = statusClass(field);
  return (
    <section className="card detail" aria-live="polite"><div key={field.id} className="swap">
      <h3>{field.label || field.name} <span className={`pill ${cls}`}>{field.status}</span></h3>
      <div className="vs">
        <div className="vs-human"><div className="caption">Human sees</div><div className="big">{pageShows(field, "nothing (not visible)")}</div></div>
        <div className="vs-agent"><div className="caption">Agent reads</div><div className={`big ${isBad(field) ? "red" : ""}`}>{field.agent_reads}</div></div>
      </div>
      {field.attack_type && (
        <p><strong>Attack vector: {attackName(field.attack_type)}.</strong> {ATTACK_TYPES[field.attack_type] ?? ""}</p>
      )}
      {field.evidence.length > 0 && <ul>{field.evidence.map((e, i) => <li key={i}>{e}</li>)}</ul>}
      <p className="caption">
        Decided by {field.decided_by}
        {field.ocr_confidence != null && ` · OCR confidence ${field.ocr_confidence.toFixed(0)}%`}
      </p>
    </div></section>
  );
}

export function FieldTable({ fields, selected, onSelect }: { fields: FieldResult[]; selected: string | null; onSelect: (id: string) => void }) {
  if (fields.length === 0) return null;
  return (
    <section className="card">
      <h3>Fields</h3>
      <div className="table-scroll" tabIndex={0} role="region" aria-label="Fields"><table className="fields">
        <thead><tr><th scope="col">Field</th><th scope="col">Human sees</th><th scope="col">Agent reads</th><th scope="col">Status</th><th scope="col">Attack vector</th></tr></thead>
        <tbody>
          {fields.map((f, i) => (
            <tr key={f.id} style={order(i)} className={selected === f.id ? "sel" : ""} onClick={() => onSelect(f.id)}>
              <th scope="row"><button type="button" aria-pressed={selected === f.id}>{f.label || f.name}</button></th>
              <td className="mono">{pageShows(f, "—")}</td>
              <td className={`mono ${isBad(f) ? "red" : ""}`}>{f.agent_reads}</td>
              <td><span className={`pill ${statusClass(f)}`}>{f.status}</span></td>
              <td>{f.attack_type ? attackName(f.attack_type) : "—"}</td>
            </tr>
          ))}
        </tbody>
      </table></div>
    </section>
  );
}

// ---------------------------------------------------------------- agent panel
const AGENT_LABEL: Record<string, string> = { accounts_payable: "AP agent", underwriter: "Underwriter agent" };

function RunCard({ title, run, loading, guard }: { title: string; run?: AgentRun; loading: boolean; guard: boolean }) {
  if (loading) return <div className="run" aria-busy="true"><div className="caption">{title}</div><div className="sk-line" /><div className="sk-line short" /></div>;
  if (!run) return <div className="run idle"><div className="caption">{title}</div><p>{guard ? "Run the agent with the guard on to see what TwoFace decides." : "Run the agent with no guard to see what it does."}</p></div>;
  const blocked = run.action === "BLOCKED";
  const cls = blocked ? "ok" : run.action === "PAY" || run.action === "APPROVE" ? (guard ? "ok" : "bad") : "warn";
  const who = AGENT_LABEL[run.agent] ?? run.agent;
  return (
    <div className={`run ${cls}`}>
      <div className="caption">{title}</div>
      {blocked ? (
        <div className="run-head"><Icon name="clean" size={28} /> Blocked before {run.agent === "accounts_payable" ? "payment" : "approval"}</div>
      ) : (
        <div className="run-head">{who}: {run.action}{run.amount ? ` ${run.amount}` : ""}{run.account ? ` → account ${run.account}` : ""}</div>
      )}
      <p>{run.headline}</p>
      {blocked && run.safe_values && Object.keys(run.safe_values).length > 0 && (
        <div className="safe"><div className="caption">What the page shows</div>
          <ul>{Object.entries(run.safe_values).map(([k, v]) => <li key={k}><span>{k.replace(/_/g, " ")}</span> <b className="mono">{v}</b></li>)}</ul></div>
      )}
      <p className="caption">{run.explanation}</p>
      {run.llm && <p className="caption">Decision made by an LLM.</p>}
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
      <h3 className="title">Hand it to the AI agent</h3>
      <div className="controls">
        {isUpload && (
          <label>Agent <select value={agent} onChange={(e) => setAgent(e.target.value)}>
            <option value="accounts_payable">Accounts payable (invoices)</option>
            <option value="underwriter">Underwriter (pay stubs, statements)</option>
          </select></label>
        )}
        <button type="button" role="switch" aria-checked={guard} className={`button toggle ${guard ? "on" : ""}`} onClick={() => setGuard(!guard)}>
          <i className="knob" aria-hidden="true" />TwoFace guard: <b>{guard ? "ON" : "OFF"}</b>
        </button>
        <button type="button" className="button primary" onClick={() => onRun(guard)} disabled={loading.on || loading.off}>Run agent</button>
        <button type="button" className="button secondary" onClick={onRunBoth} disabled={loading.on || loading.off}>Compare OFF vs ON</button>
      </div>
      {error && <ErrorCard message={error} />}
      <div className="runs" aria-live="polite">
        <RunCard title="Guard OFF" run={runs.off} loading={loading.off} guard={false} />
        <div className="arrow" aria-hidden="true">→</div>
        <RunCard title="Guard ON" run={runs.on} loading={loading.on} guard />
      </div>
    </section>
  );
}
