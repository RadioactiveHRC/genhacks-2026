import { useCallback, useEffect, useRef, useState, type CSSProperties } from "react";
import { ApiError, MAX_BYTES, getHealth, getScenarios, runAgent, verify } from "./api";
import { AgentPanel, FieldDetail, FieldTable, SplitView, VerdictBanner } from "./components";
import { direction } from "./count";
import { Analyzing, Dropzone, Empty, ErrorCard, ScenarioPicker } from "./Demo";
import { Hero } from "./Hero";
import { Reveal } from "./motion";
import { BenchmarkPage, HowItWorks } from "./Pages";
import type { AgentRun, Scenario, Source, VerifyResponse } from "./types";
import { Logo, Segmented } from "./ui";

type Tab = "demo" | "benchmark" | "how";
const TABS: [Tab, string][] = [["demo", "Demo"], ["benchmark", "Benchmark"], ["how", "How it works"]];

export default function App() {
  const [tab, setTab] = useState<Tab>("demo");
  const [scenarios, setScenarios] = useState<Scenario[]>([]);
  const [mock, setMock] = useState(false);
  const [stored, setStored] = useState(false); // the server has the sample documents' reports ready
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
  const [fresh, setFresh] = useState(true); // so does each result: coming back to this tab does not replay it
  const [dir, setDir] = useState(0); // which way the next page comes in
  const [refused, setRefused] = useState(0); // files turned away before any upload
  const results = useRef<HTMLDivElement>(null);
  const main = useRef<HTMLElement>(null);
  const requestId = useRef(0); // ignore answers from a scenario the user already left

  useEffect(() => {
    getScenarios().then(setScenarios).catch((e) => setError(e.message));
    getHealth().then((h) => { setMock(h.mock); setStored(h.stored_demos === true); }).catch(() => {});
  }, []);

  // The hero and the tiles can fill the screen, so bring each new answer to the visitor. In an effect,
  // because the page is only tall enough to scroll there once the result area has been drawn.
  useEffect(() => { if (source || refused) results.current?.scrollIntoView(); }, [source, refused]);

  // "See the benchmark" goes away with its page. Keep a keyboard user on the new page, not at the top of the document.
  useEffect(() => { if (tab !== "demo" && document.activeElement === document.body) main.current?.focus({ preventScroll: true }); }, [tab]);

  const load = useCallback(async (s: Source) => {
    const id = ++requestId.current;
    setSource(s); setLoading(true); setError(null); setData(null); setSelected(null); setRuns({}); setAgentError(null); setFresh(true);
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
    if (file.size > MAX_BYTES) {
      // Take the last document's result away too: its verdict must not be read as this file's.
      requestId.current++; setSource(null); setData(null); setLoading(false);
      setError("That file is larger than 5 MB. Please pick a smaller PDF."); setRefused((n) => n + 1);
      return;
    }
    load({ kind: "upload", file });
  };

  // `id` is the document the run is for: an answer that arrives after another was picked is dropped.
  const run = async (g: boolean, id = requestId.current) => {
    if (!source || id !== requestId.current) return;
    const key = g ? "on" : "off";
    setAgentError(null);
    setAgentLoading((l) => ({ ...l, [key]: true }));
    try {
      const r = await runAgent(source, g, agent);
      if (id === requestId.current) setRuns((old) => ({ ...old, [key]: r }));
    } catch (e) {
      if (id === requestId.current) setAgentError(e instanceof ApiError ? e.message : "Agent run failed.");
    } finally {
      setAgentLoading((l) => ({ ...l, [key]: false }));
    }
  };
  const runBoth = async () => { const id = requestId.current; await run(false, id); await run(true, id); };

  const selectedField = data?.report.fields.find((f) => f.id === selected) ?? null;
  const scenarioId = source?.kind === "scenario" ? source.id : null;

  const goTo = (t: Tab) => {
    if (t === tab) return;
    setDir(direction(TABS.map(([id]) => id), tab, t)); setTab(t); setHeroSeen(true); setFresh(!data);
    window.scrollTo({ top: 0, behavior: "instant" });
  };

  return (
    <>
      <header className="top">
        <div className="top-inner">
          <div className="wordmark"><Logo />TwoFace</div>
          <nav aria-label="Main"><Segmented nav options={TABS} value={tab} onChange={goTo} /></nav>
        </div>
      </header>

      <main key={tab} ref={main} tabIndex={-1} className="view" style={{ "--dir": dir } as CSSProperties}>
        {tab === "demo" && (
          <>
            <Hero animate={!heroSeen} onBenchmark={() => goTo("benchmark")} />

            <section id="scenarios" className="block" tabIndex={-1}>
              <h2 className="title">Pick a scenario.</h2>
              <ScenarioPicker scenarios={scenarios} active={scenarioId} onPick={(id) => load({ kind: "scenario", id })} />
              <Dropzone filename={source?.kind === "upload" ? source.file.name : null} onFile={onFile} />
            </section>

            <div ref={results} className={`results ${source || error ? "active" : ""} ${fresh ? "fresh" : ""}`}>
              {error && <ErrorCard message={error} />}
              {loading && <Analyzing />}
              {!data && !loading && !error && <Empty />}

              {data && (
                <>
                  <VerdictBanner report={data.report} mock={data.mock} stored={stored && source?.kind === "scenario"} />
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
