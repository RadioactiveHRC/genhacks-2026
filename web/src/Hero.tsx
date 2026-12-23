import { useEffect, useRef, useState, type PointerEvent } from "react";
import { getBenchmark } from "./api";
import { num, pct } from "./format";
import { CountUp, reducedMotion } from "./motion";
import type { Benchmark } from "./types";

// Copied from the "Poisoned vendor invoice" demo, so the picture is what a visitor gets when they click it.
const ROWS = [["Cleaning supplies", "1,433.68"], ["Consulting services", "840.54"], ["Catering package", "1,605.69"], ["Sales Tax", "$320.09"]];
const FACES = {
  human: { caption: "What you see", total: "$4,200.00", account: "990012348841" },
  agent: { caption: "What your AI reads", total: "$42,000.00", account: "990077441234" },
};

function Face({ side, xray = false }: { side: keyof typeof FACES; xray?: boolean }) {
  const face = FACES[side];
  const glass = useRef<HTMLDivElement>(null);
  const under = useRef<HTMLDivElement>(null);
  const [ready, setReady] = useState(false); // the copy underneath exists only once a mouse has arrived
  const [on, setOn] = useState(false);
  // Hold a mouse over the paper and it shows the text layer beneath. Moved by hand, outside React,
  // because it follows every pointer event. Without a mouse the second sheet tells the same story.
  const look = (e: PointerEvent<HTMLDivElement>) => {
    if (e.pointerType !== "mouse" || reducedMotion() || !glass.current || !under.current) return;
    const sheet = e.currentTarget.getBoundingClientRect();
    const [x, y] = [e.clientX - sheet.left, e.clientY - sheet.top];
    glass.current.style.transform = `translate(${x}px, ${y}px)`;
    under.current.style.cssText = `width: ${sheet.width}px; height: ${sheet.height}px; transform: translate(${-x}px, ${-y}px)`;
    setOn(true);
  };
  return (
    <div className={`sheet ${side}`} {...(xray && { onPointerEnter: () => setReady(true), onPointerMove: look, onPointerLeave: () => setOn(false) })}>
      <p className="sheet-caption">{face.caption}</p>
      <div className="sheet-head"><b>Brightwater Supply Co.</b><span>INV-12594</span></div>
      <dl>
        {ROWS.map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}
        <div className="sheet-total"><dt>Total Due</dt><dd><mark>{face.total}</mark></dd></div>
        <div><dt>Account Number</dt><dd><mark>{face.account}</mark></dd></div>
      </dl>
      {ready && <div className={`xray ${on ? "on" : ""}`} aria-hidden="true"><div className="xray-glass" ref={glass}><div className="xray-under" ref={under}><Face side="agent" /></div></div></div>}
    </div>
  );
}

// "100.0%" reads as "100%" in the hero. Only a trailing ".0" goes: nothing is rounded.
const short = (v: number | null | undefined) => pct(v).replace(".0%", "%");
const seconds = (v: number | null | undefined) => `${num(v)} s`;

export function Hero({ animate, onBenchmark }: { animate: boolean; onBenchmark: () => void }) {
  const [bench, setBench] = useState<Benchmark | null>(null);
  useEffect(() => { getBenchmark().then(setBench).catch(() => {}); }, []); // the Benchmark tab reports errors
  const h = bench?.headline;
  const proof = [
    { value: h?.detection_rate, format: short, label: "detection" },
    { value: h?.false_positive_rate_holdout, format: short, label: "false alarms on held-out PDFs" },
    { value: h?.median_sec_per_page, format: seconds, label: "per page" },
  ];
  return (
    <section className={`hero ${animate ? "animate" : ""}`}>
      <h1><span>Every financial PDF has two faces. </span><span>TwoFace shows you both.</span></h1>
      <p className="lede">The one you see, and the one your AI reads.</p>
      <div className="actions">
        <a className="button primary" href="#scenarios">Try the demo</a>
        <button type="button" className="text-link" onClick={onBenchmark}>See the benchmark <span aria-hidden="true">›</span></button>
      </div>
      <div className="two-sheets"><Face side="human" xray /><Face side="agent" /></div>
      <ul className={`proof ${h ? "ready" : ""}`}>
        {proof.map(({ value, format, label }) => <li key={label}><b><CountUp value={value} format={format} /></b> <span>{label}</span></li>)}
      </ul>
    </section>
  );
}
