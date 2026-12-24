import { useRef, useState, type CSSProperties } from "react";
import { dragVerdict } from "./count";
import { LAYERS } from "./layers";
import { useRing } from "./motion";
import type { Scenario } from "./types";
import { Icon } from "./ui";

export const order = (i: number) => ({ "--i": i }) as CSSProperties; // an element's place in a staggered entrance

export function ScenarioPicker({ scenarios, active, onPick }: { scenarios: Scenario[]; active: string | null; onPick: (id: string) => void }) {
  const grid = useRef<HTMLDivElement>(null);
  const ring = useRef<HTMLSpanElement>(null);
  useRing(grid, ring, ".scenario-slot.active", active);
  return (
    <div className="scenarios" ref={grid}>
      {scenarios.map((s, i) => (
        <div key={s.id} className={`scenario-slot ${active === s.id ? "active" : ""}`} style={order(i)}>
          <div className={`scenario ${active === s.id ? "active" : ""}`}>
            <button type="button" className="scenario-btn" aria-pressed={active === s.id} onClick={() => onPick(s.id)}>
              <span className="scenario-icon"><Icon name={s.expected_verdict === "PASS" ? "clean" : s.doc_type === "paystub" ? "paystub" : "invoice"} size={28} /></span>
              <b>{s.title}</b><span className="scenario-text">{s.description}</span>
              <span className="scenario-check"><Icon name="check" size={16} /></span>
            </button>
            <a className="text-link" href={`/api/scenarios/${s.id}/pdf`} download aria-label={`Download PDF: ${s.title}`}>Download PDF</a>
          </div>
        </div>
      ))}
      <span ref={ring} className="scenario-ring" aria-hidden="true" />
    </div>
  );
}

export function Dropzone({ filename, onFile }: { filename: string | null; onFile: (file: File | undefined) => void }) {
  const [drag, setDrag] = useState<"" | "over" | "reject">("");
  const input = useRef<HTMLInputElement>(null);
  return (
    <div className={`dropzone ${drag}`}
      onDragOver={(e) => { e.preventDefault(); setDrag(dragVerdict(e.dataTransfer.items)); }}
      onDragLeave={(e) => { if (!e.currentTarget.contains(e.relatedTarget as Node | null)) setDrag(""); }}
      onDrop={(e) => { e.preventDefault(); setDrag(""); onFile(e.dataTransfer.files[0]); }}>
      <input ref={input} type="file" accept="application/pdf,.pdf" hidden aria-label="PDF to check" onChange={(e) => { onFile(e.target.files?.[0]); e.target.value = ""; }} />
      <Icon name="upload" size={28} />
      <p><span className="drag-hint">Drop a PDF here, or </span><button type="button" className="text-link" onClick={() => input.current?.click()}>Upload your own PDF</button></p>
      <p className="caption">{drag === "reject" ? "That is not a PDF · " : filename ? `${filename} · ` : ""}max 5 MB, 5 pages</p>
    </div>
  );
}

const LINES = [0, 1, 2, 3, 4, 5, 6, 7];

// The server answers once, at the end, so this shows what is being looked for, not how far it has got.
export const Analyzing = () => (
  <div className="card analyzing" role="status" aria-label="Analyzing">
    <div className="scan" aria-hidden="true">
      <div className="scan-sheet">{LINES.map((n) => <i key={n} />)}</div>
      <div className="scan-sheet">{LINES.map((n) => <i key={n} />)}</div>
      <span className="scan-beam" />
    </div>
    <ol className="scan-layers">
      {LAYERS.map(([n, name, text], i) => <li key={n} style={order(i)}><b>{n}</b><h3>{name}</h3><p>{text}</p></li>)}
    </ol>
  </div>
);

export const Empty = () => (
  <div className="empty">
    <svg width="132" height="104" viewBox="0 0 132 104" aria-hidden="true">
      <g className="art-paper"><rect x="14" y="10" width="58" height="80" rx="8" /><path d="M26 30h30M26 42h34M26 54h22M40 74h20" /></g>
      <g className="art-machine"><rect x="60" y="16" width="58" height="80" rx="8" /><path d="M72 36h30M72 48h34M72 60h22" /><path className="art-red" d="M80 80h26" /></g>
    </svg>
    <p>Pick a scenario above to see both faces of a PDF.</p>
  </div>
);

export const ErrorCard = ({ message }: { message: string }) => <div className="error" role="alert"><Icon name="alert" /><span>{message}</span></div>;
