import { useEffect, useLayoutEffect, useRef, useState, type ReactNode, type RefObject } from "react";
import { countAt, toMs } from "./count";

// The few animations CSS cannot do alone: starting on scroll, and counting. All of them fail safe:
// the finished content is what React renders, and motion is only laid over it.
export const reducedMotion = () => window.matchMedia("(prefers-reduced-motion: reduce)").matches;
const token = (name: string) => toMs(getComputedStyle(document.documentElement).getPropertyValue(name));

/** Calls `enter` once: now if the element is already on screen, otherwise when it is scrolled to. */
function whenSeen(element: Element, enter: () => void): () => void {
  const { top, bottom } = element.getBoundingClientRect();
  if (top < window.innerHeight && bottom > 0) { enter(); return () => {}; }
  const watcher = new IntersectionObserver(([entry]) => {
    if (entry.isIntersecting) { watcher.disconnect(); enter(); }
  }, { rootMargin: "0px 0px -8% 0px" });
  watcher.observe(element);
  return () => watcher.disconnect();
}

// ---------------------------------------------------------------- arrive on scroll
// Only what is still below the screen is hidden while it waits, and only when motion is wanted.
export function Reveal({ children, className = "" }: { children: ReactNode; className?: string }) {
  const ref = useRef<HTMLDivElement>(null);
  const [waiting, setWaiting] = useState(false);
  useLayoutEffect(() => {
    if (reducedMotion()) return;
    let seen = false;
    const stop = whenSeen(ref.current!, () => { seen = true; setWaiting(false); });
    if (!seen) setWaiting(true);
    return stop;
  }, []);
  return <div ref={ref} className={`reveal ${waiting ? "waiting" : ""} ${className}`}>{children}</div>;
}

// ---------------------------------------------------------------- counting numbers
// The real value is always in the page, for screen readers and to hold the space. The moving digits
// are a copy on top of it, so nothing shifts and a count that never finishes cannot leave a wrong number.
export function CountUp({ value, format, from = 0, wait = false }: {
  value: number | null | undefined; format: (v: number | null | undefined) => string; from?: number; wait?: boolean;
}) {
  const box = useRef<HTMLSpanElement>(null);
  const live = useRef<HTMLSpanElement>(null);
  useLayoutEffect(() => {
    if (value == null || value === from || reducedMotion()) return;
    const [root, digits] = [box.current!, live.current!];
    let frame = 0;
    const done = () => { root.classList.remove("running"); digits.textContent = ""; };
    const stop = whenSeen(root, () => {
      const duration = token("--count");
      const start = performance.now() + (wait ? duration : 0);
      const tick = (now: number) => {
        if (now - start >= duration) return done();
        digits.textContent = format(countAt(from, value, now - start, duration));
        frame = requestAnimationFrame(tick);
      };
      digits.textContent = format(from);
      root.classList.add("running");
      frame = requestAnimationFrame(tick);
    });
    return () => { stop(); cancelAnimationFrame(frame); done(); };
  }, [value, from, wait, format]);
  return <span ref={box} className="count"><span className="count-final">{format(value)}</span><span ref={live} className="count-live" aria-hidden="true" /></span>;
}

// ---------------------------------------------------------------- one ring that slides between tiles
// It keeps to the element that matches `selector`, and only glides when it was already showing.
export function useRing(grid: RefObject<HTMLElement | null>, ring: RefObject<HTMLElement | null>, selector: string, active: string | null) {
  useEffect(() => {
    const place = (glide: boolean) => {
      const [tile, mark] = [grid.current?.querySelector<HTMLElement>(selector), ring.current];
      if (!mark) return;
      if (!tile) { mark.classList.remove("on"); return; }
      if (!glide || !mark.classList.contains("on")) mark.style.transition = "none";
      mark.style.width = `${tile.offsetWidth}px`;
      mark.style.height = `${tile.offsetHeight}px`;
      mark.style.transform = `translate(${tile.offsetLeft}px, ${tile.offsetTop}px)`;
      void mark.offsetWidth; // apply the new place before transitions come back on
      mark.style.transition = "";
      mark.classList.add("on");
    };
    place(true);
    let first = true; // an observer reports once at the start, which would cut the glide short
    const watcher = new ResizeObserver(() => { if (first) first = false; else place(false); });
    if (grid.current) watcher.observe(grid.current);
    return () => watcher.disconnect();
  }, [grid, ring, selector, active]);
}
