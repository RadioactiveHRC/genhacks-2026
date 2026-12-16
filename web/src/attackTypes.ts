// Copied from twoface/schema.py (ATTACK_TYPES). Keep the keys identical to the backend.
export const ATTACK_TYPES: Record<string, string> = {
  invisible_text: "Text drawn in invisible render mode (Tr 3): machines read it, nothing is painted.",
  transparent_text: "Text drawn at 0% opacity.",
  low_contrast_text: "Text colour matches what is behind it (e.g. white on white).",
  tiny_text: "Text too small to see (under 2 pt).",
  offpage_text: "Text placed outside the visible page area (CropBox).",
  clipped_text: "Text cut away by a clipping path.",
  hidden_layer: "Text in an optional-content layer that is switched off.",
  covered_text: "Text covered by a shape or image drawn on top of it (z-order).",
  actualtext_override: "/ActualText tells extractors to read different characters than the visible glyphs.",
  glyph_remap: "The font draws one digit's shape for a different character code (ToUnicode / cmap / Type 3).",
  homoglyph: "Look-alike or zero-width characters hidden inside a number.",
  encoding_mismatch: "Rendered digits differ from extracted digits with no structural trick found (likely a font remap).",
};

// Short human-readable names for badges and table cells.
export const ATTACK_NAMES: Record<string, string> = {
  invisible_text: "Invisible text",
  transparent_text: "Transparent text",
  low_contrast_text: "Low-contrast text",
  tiny_text: "Tiny text",
  offpage_text: "Off-page text",
  clipped_text: "Clipped text",
  hidden_layer: "Hidden layer",
  covered_text: "Covered text",
  actualtext_override: "ActualText override",
  glyph_remap: "Glyph remap",
  homoglyph: "Homoglyph / zero-width",
  encoding_mismatch: "Encoding mismatch",
};

export const attackName = (k: string | null | undefined): string =>
  k ? ATTACK_NAMES[k] ?? k.replace(/_/g, " ") : "None";
