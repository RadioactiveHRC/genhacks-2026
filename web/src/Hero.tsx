import { useEffect, useState } from "react";
import { getBenchmark } from "./api";
import { num, pct } from "./format";
import type { Benchmark } from "./types";

// Copied from the "Poisoned vendor invoice" demo, so the picture is what a visitor gets when they click it.
const ROWS = [["Cleaning supplies", "1,433.68"], ["Consulting services", "840.54"], ["Catering package", "1,605.69"], ["Sales Tax", "$320.09"]];
const FACES = {
  human: { caption: "What you see", total: "$4,200.00", account: "990012348841" },
  agent: { caption: "What your AI reads", total: "$42,000.00", account: "990077441234" },
};

function Face({ side }: { side: keyof typeof FACES }) {
  const face = FACES[side];
  return (
    <div className={`sheet ${side}`}>
      <p className="sheet-caption">{face.caption}</p>
      <div className="sheet-head"><b>Brightwater Supply Co.</b><span>INV-12594</span></div>
      <dl>
        {ROWS.map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}
        <div className="sheet-total"><dt>Total Due</dt><dd><mark>{face.total}</mark></dd></div>
        <div><dt>Account Number</dt><dd><mark>{face.account}</mark></dd></div>
      </dl>
    </div>
  );
}

// "100.0%" reads as "100%" in the hero. Only a trailing ".0" goes: nothing is rounded.
const short = (v: number | null | undefined) => pct(v).replace(".0%", "%");

export function Hero({ animate, onBenchmark }: { animate: boolean; onBenchmark: () => void }) {
  const [bench, setBench] = useState<Benchmark | null>(null);
  useEffect(() => { getBenchmark().then(setBench).catch(() => {}); }, []); // the Benchmark tab reports errors
  const h = bench?.headline;
  const proof = [
    [short(h?.detection_rate), "detection"],
    [short(h?.false_positive_rate_holdout), "false alarms on held-out PDFs"],
    [`${num(h?.median_sec_per_page)} s`, "per page"],
  ];
  return (
    <section className={`hero ${animate ? "animate" : ""}`}>
      <h1>Every financial PDF has two faces. <span>TwoFace shows you both.</span></h1>
      <p className="lede">The one you see, and the one your AI reads.</p>
      <div className="actions">
        <a className="button primary" href="#scenarios">Try the demo</a>
        <button type="button" className="text-link" onClick={onBenchmark}>See the benchmark <span aria-hidden="true">›</span></button>
      </div>
      <div className="two-sheets"><Face side="human" /><Face side="agent" /></div>
      <ul className={`proof ${h ? "ready" : ""}`}>
        {proof.map(([value, label]) => <li key={label}><b>{value}</b> <span>{label}</span></li>)}
      </ul>
    </section>
  );
}
