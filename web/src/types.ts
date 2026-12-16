// Mirrors twoface/schema.py and docs/API.md.
export type FieldStatus = "MATCH" | "MISMATCH" | "HIDDEN" | "REVIEW";
export type VerdictName = "PASS" | "REVIEW" | "BLOCK";
export type BBox = [number, number, number, number];

export interface FieldResult {
  id: string;
  page: number;
  bbox: BBox;
  kind: string;
  label: string;
  name: string;
  agent_reads: string;
  human_sees: string | null;
  status: FieldStatus;
  attack_type: string | null;
  techniques: string[];
  evidence: string[];
  ocr_confidence: number | null;
  decided_by: string;
}

export interface Report {
  filename: string;
  verdict: VerdictName;
  risk: number;
  summary: string;
  pages: { index: number; width: number; height: number }[];
  fields: FieldResult[];
  findings: { attack_type: string; page: number; bbox: BBox; text: string; detail: string }[];
  safe_values: Record<string, string>;
  layers_used: string[];
}

export interface PageImage {
  index: number;
  width: number;
  height: number;
  dpi: number;
  image: string;
}

export interface VerifyResponse {
  report: Report;
  pages: PageImage[];
  agent_text: string[];
  extractor: string;
  mock?: boolean;
}

export interface Scenario {
  id: string;
  title: string;
  description: string;
  doc_type: string;
  agent: string;
  expected_verdict: string;
}

export interface AgentRun {
  agent: string;
  guard: boolean;
  action: "PAY" | "HOLD" | "APPROVE" | "DENY" | "BLOCKED";
  headline: string;
  amount: string | null;
  account: string | null;
  verdict: VerdictName | null;
  safe_values: Record<string, string> | null;
  explanation: string;
  llm: boolean;
  mock?: boolean;
}

export interface Rate { n: number; flagged?: number; blocked?: number; rate: number | null; ci: (number | null)[] }

export interface Benchmark {
  generated_at?: string;
  split?: string;
  corpus?: Record<string, number | null>;
  headline?: Record<string, number | null>;
  per_vector?: {
    vector: string; n: number | null; blocked: number | null; flagged: number | null;
    rate: number | null; ci: (number | null)[]; attack_success?: Record<string, number | null>;
  }[];
  false_positives?: { category: string; n: number | null; flagged: number | null; blocked: number | null; rate: number | null; ci: (number | null)[] }[];
  decision_flips?: Record<string, { n: number | null; harmful: number | null; rate: number | null; ci: (number | null)[] }>;
  latency?: { median_sec_per_page: number | null; p95_sec_per_page: number | null; peak_rss_mb: number | null };
  ablation?: { layers: string; detection_rate: number | null; false_positive_rate: number | null }[];
  notes?: string[];
}

export type Source = { kind: "scenario"; id: string } | { kind: "upload"; file: File };
