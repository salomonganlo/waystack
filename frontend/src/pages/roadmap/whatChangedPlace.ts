import { type RefObject, useCallback, useEffect, useRef, useState } from "react";
import type { GapOut } from "../../api/generated/model";

/** Whose change the next path version comes from. */
export type Cause = "gap" | "step";

/** Called when a change is sent, and with null when it turns out to change nothing. */
export type Expect = (cause: Cause | null) => void;

interface WhatChangedPlace {
  underGap: boolean;
  /** For the element that the keyboard goes on from. */
  place: RefObject<HTMLDivElement | null>;
  expect: Expect;
}

/** Where "What changed" shows: under the gap form after a change there, where the click was (#192),
 * and at the top after a step. Another re-plan, such as the market's, leaves it where it is. When
 * the clicked button is gone after the change, the keyboard goes on from "What changed".
 *
 * The cause is said when the change is sent: whether its request is still under way when the new
 * version shows is a matter of chance, as the answer to another request can bring it. */
export function useWhatChanged(version: number, gap: GapOut): WhatChangedPlace {
  const [shown, setShown] = useState<{ version: number; underGap: boolean; cause: Cause | null }>({
    version,
    underGap: false,
    cause: null,
  });
  if (shown.version !== version) {
    const { cause, underGap } = shown;
    setShown({ version, underGap: cause === "gap" || (underGap && cause !== "step"), cause: null });
  }

  const place = useRef<HTMLDivElement>(null);
  const changedAt = useRef<number | null>(null);
  const expect = useCallback<Expect>(
    (cause) => {
      changedAt.current = cause && version;
      setShown((now) => ({ ...now, cause }));
    },
    [version],
  );
  // biome-ignore lint/correctness/useExhaustiveDependencies: a button can go with either of them
  useEffect(() => {
    if (changedAt.current === null || changedAt.current === version) return;
    if (document.activeElement !== document.body) return;
    changedAt.current = null;
    place.current?.focus({ preventScroll: true });
  }, [version, gap]);

  return { underGap: shown.underGap, place, expect };
}
