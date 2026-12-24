import type { AgentRun, Benchmark, Scenario, Source, VerifyResponse } from "./types";

export const MAX_BYTES = 5 * 1024 * 1024;

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

// Turn any failed response into a readable message (413/422/503 get friendly wording).
async function check(res: Response): Promise<Response> {
  if (res.ok) return res;
  let detail = "";
  try {
    const body = await res.json();
    detail = typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail ?? "");
  } catch {
    /* body was not JSON */
  }
  if (res.status === 413) throw new ApiError(413, "That file is too large. The limit is 5 MB.");
  if (res.status === 422) throw new ApiError(422, detail || "That file is not a PDF we can read (PDFs only, up to 5 pages).");
  // 503: the server checks one PDF at a time and its short queue is full. The host's proxy can
  // also answer 503 (with no JSON) while the app restarts, so there is a fallback message.
  if (res.status === 503) throw new ApiError(503, detail || "TwoFace is busy right now. Try again in a few seconds.");
  throw new ApiError(res.status, detail || `The server returned an error (${res.status}).`);
}

async function request(input: string, init?: RequestInit): Promise<Response> {
  try {
    return await check(await fetch(input, init));
  } catch (e) {
    if (e instanceof ApiError) throw e;
    throw new ApiError(0, "Cannot reach the TwoFace server. Is the API running on port 8000?");
  }
}

const form = (file: File): FormData => {
  const f = new FormData();
  f.append("file", file);
  return f;
};

export const getScenarios = async (): Promise<Scenario[]> => (await request("/api/scenarios")).json();
export const getHealth = async (): Promise<{ ok: boolean; mock: boolean; stored_demos?: boolean }> => (await request("/api/health")).json();

export const verify = async (s: Source): Promise<VerifyResponse> =>
  (s.kind === "scenario"
    ? await request(`/api/scenarios/${s.id}/verify`, { method: "POST" })
    : await request("/api/verify", { method: "POST", body: form(s.file) })
  ).json();

export const runAgent = async (s: Source, guard: boolean, agent: string): Promise<AgentRun> =>
  (s.kind === "scenario"
    ? await request(`/api/scenarios/${s.id}/agent?guard=${guard}`, { method: "POST" })
    : await request(`/api/agent?agent=${agent}&guard=${guard}`, { method: "POST", body: form(s.file) })
  ).json();

// null means "not generated yet" (404).
export async function getBenchmark(): Promise<Benchmark | null> {
  try {
    const res = await fetch("/api/benchmark");
    if (res.status === 404) return null;
    return (await check(res)).json();
  } catch (e) {
    if (e instanceof ApiError) throw e;
    throw new ApiError(0, "Cannot reach the TwoFace server.");
  }
}
