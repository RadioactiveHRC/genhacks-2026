// The arithmetic behind the counting numbers, kept away from React so it can be tested on its own.

/** "600ms" or ".6s" (the build may rewrite one as the other) to milliseconds. */
export const toMs = (css: string): number => (parseFloat(css) || 0) * (css.trim().endsWith("ms") ? 1 : 1000);

/** Where a count from `from` to `to` stands after `elapsed` ms. It ends exactly on `to`, never near it. */
export function countAt(from: number, to: number, elapsed: number, duration: number): number {
  if (!(duration > 0) || elapsed >= duration) return to;
  if (elapsed <= 0) return from;
  return to + (from - to) * (1 - elapsed / duration) ** 4; // starts fast, lands softly
}

/** 1, -1 or 0: which way the next page comes in, so moving right in the menu moves right on screen. */
export const direction = <T>(order: readonly T[], from: T, to: T): number => Math.sign(order.indexOf(to) - order.indexOf(from));

/** What a file being dragged looks like, from the only thing a browser tells us before the drop. */
export function dragVerdict(items: ArrayLike<{ kind: string; type: string }>): "over" | "reject" {
  const file = Array.from(items).find((item) => item.kind === "file");
  return file?.type && file.type !== "application/pdf" ? "reject" : "over"; // no type = unknown, so welcome it
}
