import { useCallback, useEffect, useRef } from "react";
import { useBlocker } from "react-router";

const QUESTION = "Leave this page? The evidence you typed is not sent yet.";

/** Asks before the page is left while evidence is typed and not sent (#187). A router has room for
 * one blocker, so the page has it and each step's form says whether it holds something. */
export function useUnsavedEvidence(): (skill: string, unsaved: boolean) => void {
  const forms = useRef(new Set<string>());
  const blocker = useBlocker(
    ({ currentLocation, nextLocation }) =>
      forms.current.size > 0 && currentLocation.pathname !== nextLocation.pathname,
  );
  useEffect(() => {
    if (blocker.state !== "blocked") return;
    if (window.confirm(QUESTION)) blocker.proceed();
    else blocker.reset();
  }, [blocker]);
  useEffect(() => {
    // Out of the website: the browser asks, in words of its own.
    const ask = (event: BeforeUnloadEvent) => {
      if (forms.current.size > 0) event.preventDefault();
    };
    window.addEventListener("beforeunload", ask);
    return () => window.removeEventListener("beforeunload", ask);
  }, []);
  return useCallback((skill, unsaved) => {
    if (unsaved) forms.current.add(skill);
    else forms.current.delete(skill);
  }, []);
}
