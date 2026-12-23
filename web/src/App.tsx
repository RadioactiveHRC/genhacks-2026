import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, MAX_BYTES, getHealth, getScenarios, runAgent, verify } from "./api";
import { AgentPanel, FieldDetail, FieldTable, SplitView, VerdictBanner } from "./components";
import { BenchmarkPage, HowItWorks } from "./Pages";
import type { AgentRun, Scenario, Source, VerifyResponse } from "./types";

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
  const fileInput = useRef<HTMLInputElement>(null);
  const requestId = useRef(0); // ignore answers from a scenario the user already left

  useEffect(() => {
    getScenarios().then(setScenarios).catch((e) => setError(e.message));
    getHealth().then((h) => setMock(h.mock)).catch(() => {});
  }, []);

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

  return (
    <div className="app">
      <header className="top">
        <div>
          <div className="wordmark"><span className="logo" aria-hidden="true" />TwoFace</div>
          <p className="tagline">Every financial PDF has two faces: the one you see, and the one your AI reads.</p>
        </div>
        <nav aria-label="Main">
          {TABS.map(([id, label]) => (
            <button key={id} className={tab === id ? "tab active" : "tab"} aria-current={tab === id ? "page" : undefined} onClick={() => setTab(id)}>{label}</button>
          ))}
        </nav>
      </header>

      <main>
        {tab === "demo" && (
          <div className="stack">
            <section className="card">
              <div className="scenarios">
                {scenarios.map((s) => (
                  <div key={s.id} className={`scenario ${scenarioId === s.id ? "active" : ""}`}>
                    <button className="scenario-btn" onClick={() => load({ kind: "scenario", id: s.id })}>
                      <b>{s.title}</b><span>{s.description}</span>
                    </button>
                    <a href={`/api/scenarios/${s.id}/pdf`} download>Download this PDF</a>
                  </div>
                ))}
              </div>
              <div className="upload">
                <input ref={fileInput} type="file" accept="application/pdf,.pdf" hidden onChange={(e) => { onFile(e.target.files?.[0]); e.target.value = ""; }} />
                <button className="secondary" onClick={() => fileInput.current?.click()}>Upload your own PDF</button>
                <span className="muted">max 5 MB, 5 pages</span>
              </div>
            </section>

            {error && <div className="error" role="alert">{error}</div>}
            {loading && <div className="card skeleton" aria-busy="true"><div className="sk-line" /><div className="sk-line" /><div className="sk-line short" /><span className="spinner" aria-label="Analyzing" /></div>}
            {!data && !loading && !error && <div className="card empty"><p>Pick a scenario above to see both faces of a PDF.</p></div>}

            {data && (
              <>
                <VerdictBanner report={data.report} mock={data.mock} />
                <SplitView data={data} selected={selected} onSelect={setSelected} />
                <FieldDetail field={selectedField} />
                <FieldTable fields={data.report.fields} selected={selected} onSelect={setSelected} />
                <AgentPanel guard={guard} setGuard={setGuard} runs={runs} loading={agentLoading} onRun={run} onRunBoth={runBoth}
                  error={agentError} isUpload={source?.kind === "upload"} agent={agent} setAgent={setAgent} />
              </>
            )}
          </div>
        )}
        {tab === "benchmark" && <BenchmarkPage />}
        {tab === "how" && <HowItWorks />}
      </main>
      <footer>{mock ? "Mock mode: serving sample reports. " : ""}Demo documents are synthetic.</footer>
    </div>
  );
}
