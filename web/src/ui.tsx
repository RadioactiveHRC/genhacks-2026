import { useEffect, useRef, useState, type CSSProperties, type ReactNode } from "react";

export const Logo = () => <span className="logo" aria-hidden="true" />;

// ---------------------------------------------------------------- segmented control
// One sliding pill for the main tabs, the phone's face switch and the code window.
export function Segmented<T extends string>({ options, value, onChange, nav = false }: {
  options: [T, string][]; value: T; onChange: (v: T) => void; nav?: boolean;
}) {
  const index = options.findIndex(([id]) => id === value);
  return (
    <div className="segmented" style={{ "--n": options.length, "--i": index } as CSSProperties}>
      <span className="segmented-pill" aria-hidden="true" />
      {options.map(([id, label]) => (
        <button key={id} type="button" onClick={() => onChange(id)}
          {...(nav ? { "aria-current": value === id ? ("page" as const) : undefined } : { "aria-pressed": value === id })}>{label}</button>
      ))}
    </div>
  );
}

// ---------------------------------------------------------------- fade up on scroll
export function Reveal({ children, className = "" }: { children: ReactNode; className?: string }) {
  const ref = useRef<HTMLDivElement>(null);
  const [shown, setShown] = useState(false);
  useEffect(() => {
    const watcher = new IntersectionObserver(([entry]) => {
      if (entry.isIntersecting) { setShown(true); watcher.disconnect(); }
    }, { rootMargin: "0px 0px -8% 0px" });
    watcher.observe(ref.current!);
    return () => watcher.disconnect();
  }, []);
  return <div ref={ref} className={`reveal ${shown ? "shown" : ""} ${className}`}>{children}</div>;
}

// ---------------------------------------------------------------- icons (24px line art)
const PATHS = {
  invoice: "M6 3h9l4 4v14H6zM15 3v4h4M9 12h7M9 16h4",
  paystub: "M3 6h18v12H3zM12 9.5a2.5 2.5 0 1 0 0 5 2.5 2.5 0 0 0 0-5M6 9v0M18 15v0",
  clean: "M12 3l8 3v6c0 4.5-3.4 7.8-8 9-4.6-1.2-8-4.5-8-9V6zM8.5 12l2.5 2.5 4.5-5",
  upload: "M12 16V4M7 9l5-5 5 5M4 16v4h16v-4",
  check: "M5 12.5l4.5 4.5L19 7.5",
  cross: "M6 6l12 12M18 6L6 18",
  eye: "M2 12s3.6-7 10-7 10 7 10 7-3.6 7-10 7S2 12 2 12zM12 9a3 3 0 1 0 0 6 3 3 0 0 0 0-6",
  chip: "M7 7h10v10H7zM10 3v4M14 3v4M10 17v4M14 17v4M3 10h4M3 14h4M17 10h4M17 14h4",
  question: "M9 9a3 3 0 1 1 4.2 2.8c-.8.4-1.2 1-1.2 1.9V14M12 18v0",
} as const;
export type IconName = keyof typeof PATHS;

export const Icon = ({ name, size = 24 }: { name: IconName; size?: number }) => (
  <svg className="icon" width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor"
    strokeWidth="1.75" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d={PATHS[name]} /></svg>
);
