import { useCallback, useEffect, useRef, useState } from "react";
import { useLocation } from "react-router";
import type { StepOut } from "../../api/generated/model";
import { keepInPlace } from "../../focus";
import { stepKey } from "./words";

export interface OpenSteps {
  /** `step` is its `stepKey`. */
  isOpen: (step: string, byItself: boolean) => boolean;
  /** Undefined: open or folded by itself again. */
  toggle: (step: string, open: boolean | undefined) => void;
}

/** Which steps are open: those the developer opened, and the one that the address names, as the
 * skill map's links do (#219). Kept by `stepKey`, as a re-plan can give the number to another step. */
export function useOpenSteps(steps: StepOut[]): OpenSteps {
  const [chosen, setChosen] = useState<Readonly<Record<string, boolean | undefined>>>({});
  const toggle = useCallback(
    (step: string, open: boolean | undefined) => setChosen((now) => ({ ...now, [step]: open })),
    [],
  );
  const location = useLocation();
  const followed = useRef<typeof location | null>(null);
  const letGo = useRef(() => {});
  useEffect(() => () => letGo.current(), []);
  useEffect(() => {
    if (followed.current === location) return;
    letGo.current();
    if (location.hash === "") return;
    // After the page's own effects, which put the keyboard at the start of a new page.
    const frame = requestAnimationFrame(() => {
      // Once, also without such a step: one that a later re-plan makes is not what was asked for.
      followed.current = location;
      const target = document.getElementById(location.hash.slice(1));
      if (target === null) return;
      const step = steps.find(({ position }) => target.id === `step-${position}`);
      if (step) toggle(stepKey(steps, step), true);
      letGo.current = goTo(target);
    });
    return () => cancelAnimationFrame(frame);
  }, [location, steps, toggle]);

  return { isOpen: (step, byItself) => chosen[step] ?? byItself, toggle };
}

/** Scrolls to a part of the page, keeps it in place while the rest loads, and lets the keyboard go
 * on from there, as a plain link does. Gives the function that lets it go. */
function goTo(target: HTMLElement): () => void {
  const summary = target.closest("summary") ?? target.querySelector(":scope > details > summary");
  const place = summary instanceof HTMLElement ? summary : target;
  if (place === target && target.tabIndex < 0) target.tabIndex = -1;
  place.focus({ preventScroll: true });
  return keepInPlace(target);
}
