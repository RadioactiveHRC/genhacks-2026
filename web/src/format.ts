export const pct = (v: number | null | undefined, d = 1) => (v == null ? "—" : `${(v * 100).toFixed(d)}%`);
export const num = (v: number | null | undefined, d = 2) => (v == null ? "—" : v.toFixed(d));
export const ci = (c?: (number | null)[]) => (c && c[0] != null && c[1] != null ? `${pct(c[0], 0)} to ${pct(c[1], 0)}` : "—");
