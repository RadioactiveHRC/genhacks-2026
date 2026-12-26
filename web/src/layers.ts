// The three layers: number, name, and what each one does.
export const LAYERS = [
  ["Layer 1", "Structural PDF forensics", "invisible, tiny, off-page and covered text, /ActualText overrides"],
  ["Layer 2", "Targeted numeric OCR", "read only money, dates and account crops; this is what catches font glyph remaps"],
  ["Layer 3", "Vision-LLM tiebreaker", "optional: only when OCR disagrees and Layer 1 found no trick"],
] as const;
