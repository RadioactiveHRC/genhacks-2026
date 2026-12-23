import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, MAX_BYTES, getHealth, getScenarios, runAgent, verify } from "./api";
import { AgentPanel, FieldDetail, FieldTable, SplitView, VerdictBanner } from "./components";
import { Hero } from "./Hero";
import { BenchmarkPage, HowItWorks } from "./Pages";
import type { AgentRun, Scenario, Source, VerifyResponse } from "./types";
import { Icon, Logo, Reveal, Segmented } from "./ui";

type Tab = "demo" | "benchmark" | "how";
const TABS: [Tab, string][] = [["demo", "Demo"], ["benchmark", "Benchmark"], ["how", "How it works"]];

export default function App() {
  const [tab, setTab] = useState<Tab>("demo");
  const [scenarios, setScenarios] = useState<Scenario[]>([]);
  const [mock, setMock] = useState(false);
  const [source, setSource] = useState<Source | null>(null);
  const [data, setData] = useState<VerifyResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [selected, setSelected] = useState<string | null>(null);
  const [guard, setGuard] = useState(true);
  const [agent, setAgent] = useState("accounts_payable");
  const [runs, setRuns] = useState<{ off?: AgentRun; on?: AgentRun }>({});
  const [agentLoading, setAgentLoading] = useState({ off: false, on: false });
  const [agentError, setAgentError] = useState<string | null>(null);
  const [heroSeen, setHeroSeen] = useState(false); // the opening animation plays once per visit
  const [dragging, setDragging] = useState(false);
  const results = useRef<HTMLDivElement>(null);
  const fileInput = useRef<HTMLInputElement>(null);
  const requestId = useRef(0); // ignore answers from a scenario the user already left

  useEffect(() => {
    getScenarios().then(setScenarios).catch((e) => setError(e.message));
    getHealth().then((h) => setMock(h.mock)).catch(() => {});
  }, []);

  // The hero and the tiles can fill the screen, so bring each new answer to the visitor. In an effect,
  // because the page is only tall enough to scroll there once the result area has been drawn.
  useEffect(() => { if (source) results.current?.scrollIntoView(); }, [source]);

  const load = useCallback(async (s: Source) => {
    const id = ++requestId.current;
    setSource(s); setLoading(true); setError(null); setData(null); setSelected(null); setRuns({}); setAgentError(null);
    if (s.kind === "scenario") setAgent(scenarios.find((x) => x.id === s.id)?.agent ?? "accounts_payable");
    try {
      const d = await verify(s);
      if (id !== requestId.current) return;
      setData(d);
      // Auto-select the most suspicious field so the detail card is never empty.
      setSelected(d.report.fields.find((f) => f.status === "MISMATCH" || f.status === "HIDDEN")?.id ?? null);
    } catch (e) {
      if (id === requestId.current) setError((e as Error).message);
    } finally {
      if (id === requestId.current) setLoading(false);
    }
  }, [scenarios]);

  const onFile = (file: File | undefined) => {
    if (!file) return;
    if (file.size > MAX_BYTES) { setError("That file is larger than 5 MB. Please pick a smaller PDF."); return; }
    load({ kind: "upload", file });
  };

  const run = async (g: boolean) => {
    if (!source) return;
    const key = g ? "on" : "off";
    setAgentError(null);
    setAgentLoading((l) => ({ ...l, [key]: true }));
    try {
      const r = await runAgent(source, g, agent);
      setRuns((old) => ({ ...old, [key]: r }));
    } catch (e) {
      setAgentError(e instanceof ApiError ? e.message : "Agent run failed.");
    } finally {
      setAgentLoading((l) => ({ ...l, [key]: false }));
    }
  };
  const runBoth = async () => { await run(false); await run(true); };

  const selectedField = data?.report.fields.find((f) => f.id === selected) ?? null;
  const scenarioId = source?.kind === "scenario" ? source.id : null;

  const goTo = (t: Tab) => { setTab(t); setHeroSeen(true); window.scrollTo({ top: 0, behavior: "instant" }); };

  return (
    <>
      <header className="top">
        <div className="top-inner">
          <div className="wordmark"><Logo />TwoFace</div>
          <nav aria-label="Main"><Segmented nav options={TABS} value={tab} onChange={goTo} /></nav>
        </div>
      </header>

      <main key={tab} className="view">
        {tab === "demo" && (
          <>
            <Hero animate={!heroSeen} onBenchmark={() => goTo("benchmark")} />

            <section id="scenarios" className="block" tabIndex={-1}>
              <h2 className="title">Pick a scenario.</h2>
              <div className="scenarios">
                {scenarios.map((s) => {
                  const active = scenarioId === s.id;
                  return (
                    <div key={s.id} className={`scenario ${active ? "active" : ""}`}>
                      <button type="button" className="scenario-btn" aria-pressed={active} onClick={() => load({ kind: "scenario", id: s.id })}>
                        <span className="scenario-icon"><Icon name={s.expected_verdict === "PASS" ? "clean" : s.doc_type === "paystub" ? "paystub" : "invoice"} size={28} /></span>
                        <b>{s.title}</b><span className="scenario-text">{s.description}</span>
                        <span className="scenario-check"><Icon name="check" size={16} /></span>
                      </button>
                      <a className="text-link" href={`/api/scenarios/${s.id}/pdf`} download aria-label={`Download PDF: ${s.title}`}>Download PDF</a>
                    </div>
                  );
                })}
              </div>
              <div className={`dropzone ${dragging ? "over" : ""}`}
                onDragOver={(e) => { e.preventDefault(); setDragging(true); }}
                onDragLeave={(e) => { if (!e.currentTarget.contains(e.relatedTarget as Node | null)) setDragging(false); }}
                onDrop={(e) => { e.preventDefault(); setDragging(false); onFile(e.dataTransfer.files[0]); }}>
                <input ref={fileInput} type="file" accept="application/pdf,.pdf" hidden aria-label="PDF to check" onChange={(e) => { onFile(e.target.files?.[0]); e.target.value = ""; }} />
                <Icon name="upload" size={28} />
                <p><span className="drag-hint">Drop a PDF here, or </span><button type="button" className="text-link" onClick={() => fileInput.current?.click()}>Upload your own PDF</button></p>
                <p className="caption">{source?.kind === "upload" ? `${source.file.name} · ` : ""}max 5 MB, 5 pages</p>
              </div>
            </section>

            <div ref={results} className={`results ${source ? "active" : ""}`}>
              {error && <div className="error" role="alert">{error}</div>}
              {loading && <div className="card skeleton" role="status" aria-label="Analyzing"><span className="spinner" /><div className="sk-badge" /><div className="sk-faces"><div /><div /></div></div>}
              {!data && !loading && !error && <div className="empty"><EmptyArt /><p>Pick a scenario above to see both faces of a PDF.</p></div>}

              {data && (
                <>
                  <VerdictBanner report={data.report} mock={data.mock} />
                  <SplitView data={data} selected={selected} onSelect={setSelected} />
                  <Reveal><FieldDetail field={selectedField} /></Reveal>
                  <Reveal><FieldTable fields={data.report.fields} selected={selected} onSelect={setSelected} /></Reveal>
                  <Reveal><AgentPanel guard={guard} setGuard={setGuard} runs={runs} loading={agentLoading} onRun={run} onRunBoth={runBoth}
                    error={agentError} isUpload={source?.kind === "upload"} agent={agent} setAgent={setAgent} /></Reveal>
                </>
              )}
            </div>
          </>
        )}
        {tab === "benchmark" && <BenchmarkPage />}
        {tab === "how" && <HowItWorks />}
      </main>
      <footer>
        <div className="wordmark"><Logo />TwoFace</div>
        <p>Built at GenHacks 2026</p>
        <p>{mock ? "Mock mode: serving sample reports. " : ""}Demo documents are synthetic.</p>
      </footer>
    </>
  );
}

const EmptyArt = () => (
  <svg width="132" height="104" viewBox="0 0 132 104" aria-hidden="true">
    <g className="art-paper"><rect x="14" y="10" width="58" height="80" rx="8" /><path d="M26 30h30M26 42h34M26 54h22M40 74h20" /></g>
    <g className="art-machine"><rect x="60" y="16" width="58" height="80" rx="8" /><path d="M72 36h30M72 48h34M72 60h22" /><path className="art-red" d="M80 80h26" /></g>
  </svg>
);
