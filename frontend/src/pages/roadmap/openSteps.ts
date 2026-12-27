import { useCallback, useEffect, useRef, useState } from "react";
import { useLocation } from "react-router";
import type { StepOut } from "../../api/generated/model";
import { skillKey } from "./words";

export interface OpenSteps {
  isOpen: (skill: string, byItself: boolean) => boolean;
  /** Undefined: open or folded by itself again. */
  toggle: (skill: string, open: boolean | undefined) => void;
}

/** Which steps are open: those the developer opened, and the one that the address names, as the
 * skill map's links do (#219). Kept by skill, as a re-plan can give the number to another step. */
export function useOpenSteps(steps: StepOut[]): OpenSteps {
  const [chosen, setChosen] = useState<Readonly<Record<string, boolean | undefined>>>({});
  const toggle = useCallback(
    (skill: string, open: boolean | undefined) => setChosen((now) => ({ ...now, [skill]: open })),
    [],
  );
  const location = useLocation();
  const followed = useRef<typeof location | null>(null);
  useEffect(() => {
    if (location.hash === "" || followed.current === location) return;
    // After the page's own effects, which put the keyboard at the start of a new page.
    const frame = requestAnimationFrame(() => {
      // Once, also without such a step: one that a later re-plan makes is not what was asked for.
      followed.current = location;
      const target = document.getElementById(location.hash.slice(1));
      if (target === null) return;
      const step = steps.find(({ position }) => target.id === `step-${position}`);
      if (step) toggle(skillKey(step.skill), true);
      goTo(target);
    });
    return () => cancelAnimationFrame(frame);
  }, [location, steps, toggle]);

  return { isOpen: (skill, byItself) => chosen[skill] ?? byItself, toggle };
}

/** Scrolls to a part of the page and lets the keyboard go on from there, as a plain link does. */
function goTo(target: HTMLElement): void {
  target.scrollIntoView();
  const summary = target.closest("summary") ?? target.querySelector(":scope > details > summary");
  const place = summary instanceof HTMLElement ? summary : target;
  if (place === target && target.tabIndex < 0) target.tabIndex = -1;
  place.focus({ preventScroll: true });
}
