// The motion rules, checked on the source: `npm test`. No packages beyond the ones the build uses.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { after, before, test } from "node:test";
import { createElement as h } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createServer } from "vite";
import { countAt, direction, dragVerdict, toMs } from "../src/count.ts";

const read = (name) => readFileSync(new URL(`../src/${name}`, import.meta.url), "utf8").replace(/\/\*[\s\S]*?\*\//g, "");
const motion = read("motion.css");
const css = motion + read("styles.css");
const values = (property) => [...css.matchAll(new RegExp(`(?<![-\\w])${property}:\\s*([^;}]+)`, "g"))].map((m) => m[1].trim());

// Compiles the .tsx files the way the site does. No port is opened.
let vite;
before(async () => { vite = await createServer({ server: { middlewareMode: true, hmr: false, ws: false }, appType: "custom", logLevel: "error" }); });
after(() => vite.close());
const load = (name) => vite.ssrLoadModule(`/src/${name}`);

// ---------------------------------------------------------------- numbers
test("a count starts at one value and ends exactly on the other", () => {
  assert.equal(countAt(0.875, 0, 0, 600), 0.875);
  assert.equal(countAt(0.875, 0, 600, 600), 0);
  assert.equal(countAt(0, 0.9139784946236559, 9999, 600), 0.9139784946236559);
  assert.equal(countAt(0, 1, 5, 0), 1); // no duration: go straight to the answer
  const steps = [0, 100, 200, 300, 400, 500, 600].map((t) => countAt(0, 1, t, 600));
  assert.deepEqual(steps, [...steps].sort((a, b) => a - b)); // never overshoots, so it never shows more than the truth
});

test("CSS times are read in both units", () => {
  assert.equal(toMs(" 600ms"), 600);
  assert.equal(toMs(".6s"), 600);
  assert.equal(toMs(""), 0);
});

test("pages come in from the side you are moving towards", () => {
  const order = ["demo", "benchmark", "how"];
  assert.equal(direction(order, "demo", "how"), 1);
  assert.equal(direction(order, "how", "benchmark"), -1);
});

test("only a file known not to be a PDF is refused while dragging", () => {
  assert.equal(dragVerdict([{ kind: "file", type: "application/pdf" }]), "over");
  assert.equal(dragVerdict([{ kind: "file", type: "image/png" }]), "reject");
  assert.equal(dragVerdict([{ kind: "file", type: "" }]), "over"); // some systems do not say
});

// ---------------------------------------------------------------- content first, motion second
test("the server-side markup already holds the real number and hides nothing", async () => {
  const { CountUp, Reveal } = await load("motion.tsx");
  const { pct } = await load("format.ts");
  assert.match(renderToStaticMarkup(h(CountUp, { value: 0, from: 0.875, format: (v) => pct(v) })), /count-final">0\.0%</);
  assert.doesNotMatch(renderToStaticMarkup(h(Reveal, null, "text")), /waiting/);
});

test("the dots are the benchmark's own counts", async () => {
  const { Dots } = await load("Pages.tsx");
  const count = (props, cls) => (renderToStaticMarkup(h(Dots, props)).match(new RegExp(`class="${cls}"`, "g")) ?? []).length;
  assert.equal(count({ n: 72, harmful: 63 }, "hit"), 63);
  assert.equal(count({ n: 72, harmful: 63 }, ""), 9);
  assert.equal(count({ n: 72, harmful: 0, was: 63 }, "was"), 63);
  assert.equal(count({ n: 72, harmful: 2, was: 63 }, "hit"), 2); // a miss with the guard on would stay red
  assert.equal(renderToStaticMarkup(h(Dots, { n: null, harmful: null })), "");
});

test("the three limitations are all still on the page", async () => {
  const { HowItWorks } = await load("Pages.tsx");
  const html = renderToStaticMarkup(h(HowItWorks));
  for (const line of ["Conventional forgery (both the pixels and the text layer edited).",
    "Severely degraded or low-DPI scans.", "Vision-only pipelines that never read the text layer."]) assert.ok(html.includes(`<li>${line}</li>`), line);
});

// ---------------------------------------------------------------- house rules for the CSS
test("keyframes move only transform, opacity and a drawn stroke", () => {
  const frames = [...motion.matchAll(/@keyframes ([\w-]+) \{((?:[^{}]*\{[^{}]*\})*)/g)];
  assert.ok(frames.length > 15);
  for (const [, name, body] of frames)
    for (const [, property] of body.matchAll(/([\w-]+):/g))
      assert.match(property, /^(transform|opacity|stroke-dasharray|stroke-dashoffset)$/, `${name} animates ${property}`);
});

test("transitions name cheap properties, never all", () => {
  for (const value of values("transition"))
    for (const part of value.split(","))
      assert.match(part.trim(), /^(none|transform|opacity|background-color|text-decoration-color)\b/, value);
});

test("times come from tokens.css", () => {
  for (const value of [...values("animation"), ...values("animation-delay"), ...values("transition")])
    assert.doesNotMatch(value, /(?<![\w-])[\d.]+m?s\b/, value);
});

test("nothing is slower than 600 ms except the hero and the loading loop", () => {
  for (const [, name, time] of read("tokens.css").matchAll(/--([\w-]+): ([\d.]+m?s);/g))
    if (!["hero", "loop"].includes(name)) assert.ok(toMs(time) <= 600, `--${name}`);
});

test("only loading states loop", () => {
  const looping = [...motion.matchAll(/([^{}]+)\{[^{}]*\binfinite\b/g)].map((m) => m[1].trim());
  assert.deepEqual(looping.sort(), [".scan-beam", ".scan-layers b::before", ".sk-line", ".spinner"]);
});

test("an entrance that never runs leaves its content visible", () => {
  for (const value of values("animation")) assert.doesNotMatch(value, /\b(both|forwards)\b/, value);
});

test("reduced motion switches everything off and hides nothing", () => {
  const block = motion.slice(motion.indexOf("@media (prefers-reduced-motion: reduce)"), motion.indexOf("@media print"));
  assert.match(block, /\*, \*::before, \*::after \{ animation: none !important; transition: none !important; \}/);
  assert.match(block, /\.reveal\.waiting \{ opacity: 1; transform: none; \}/);
});

// ---------------------------------------------------------------- interrupted states
// There is no browser here, so these read the source for the line that keeps each state honest.
test("on a phone, switching faces does not make the boxes wait and fade in again", () => {
  assert.match(motion, /\.fresh \.switched \.box \{ animation: none; \}/);
  assert.match(read("components.tsx"), /setFace\(f\); setSwitched\(true\);/);
});

test("an answer about a document the visitor has left is dropped", () => {
  const app = read("App.tsx");
  assert.match(app, /if \(id === requestId\.current\) setRuns\(/);
  assert.match(app, /if \(id === requestId\.current\) setAgentError\(/);
  assert.match(app, /await run\(false, id\); await run\(true, id\);/);
});

test("a refused file takes the last document's verdict off the screen", () => {
  const refuse = read("App.tsx").match(/file\.size > MAX_BYTES\) \{([\s\S]*?)return;/)[1];
  assert.match(refuse, /requestId\.current\+\+; setSource\(null\); setData\(null\); setLoading\(false\);/);
});

test("a page change never leaves keyboard focus on nothing", () => {
  assert.match(read("App.tsx"), /document\.activeElement === document\.body\) main\.current\?\.focus\(/);
});

test("a count in the hero never runs into its label, and the total fits the narrowest phone", () => {
  assert.match(motion, /\.proof \.count-live \{ left: auto; right: 0; \}/);
  assert.match(css, /@media \(max-width: 359px\) \{ \.sheet-total dd \{ font-size: 18px; \}/);
});
