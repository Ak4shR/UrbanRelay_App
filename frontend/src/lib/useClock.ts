import { useEffect, useState } from "react";

export const prefersReducedMotion = () =>
  typeof window !== "undefined" && window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;

/** A ~30 fps animation clock in performance.now() milliseconds (1 fps when motion is reduced). */
export function useClock(): number {
  const [now, setNow] = useState(() => performance.now());
  useEffect(() => {
    if (prefersReducedMotion()) {
      const id = window.setInterval(() => setNow(performance.now()), 1000);
      return () => window.clearInterval(id);
    }
    let raf = 0;
    let last = 0;
    const loop = (t: number) => {
      if (t - last > 33) {
        last = t;
        setNow(t);
      }
      raf = requestAnimationFrame(loop);
    };
    raf = requestAnimationFrame(loop);
    return () => cancelAnimationFrame(raf);
  }, []);
  return now;
}
