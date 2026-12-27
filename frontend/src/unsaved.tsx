/** Asks before unsaved answers are lost (#187): on a link inside the website, on Back, and before
 * switching developer. Closing the tab, or going to another site, gets the browser's own question.
 *
 * A form says `useUnsaved(…)`. The router allows one blocker at a time, so it is here, for all. */

import {
  createContext,
  type ReactNode,
  type RefObject,
  useCallback,
  useContext,
  useEffect,
  useId,
  useRef,
  useState,
} from "react";
import { useBlocker } from "react-router";
import { Button } from "./ui";
import { type UnsavedForms, unsavedForms } from "./unsavedForms";

interface Unsaved {
  /** Changed in place: a form that is saved may be left at once, before anything renders again. */
  forms: UnsavedForms;
  leaving: (leave: () => void) => void;
}

const UnsavedContext = createContext<Unsaved | null>(null);

function useUnsavedContext(): Unsaved {
  const unsaved = useContext(UnsavedContext);
  if (unsaved === null) throw new Error("unsaved answers outside <UnsavedAnswers>");
  return unsaved;
}

/** While `unsaved`, leaving the page asks first. Call what it returns when the answers are saved,
 * before going to another page. */
export function useUnsaved(unsaved: boolean): () => void {
  const { forms } = useUnsavedContext();
  const form = useId();
  useEffect(() => {
    if (!unsaved) return;
    const ask = (event: BeforeUnloadEvent) => {
      if (forms.has(form)) event.preventDefault();
    };
    forms.add(form);
    window.addEventListener("beforeunload", ask);
    return () => {
      forms.forget(form);
      window.removeEventListener("beforeunload", ask);
    };
  }, [unsaved, forms, form]);
  return useCallback(() => void forms.forget(form), [forms, form]);
}

/** `leaving(leave)` runs `leave` at once, or after asking when there are unsaved answers. For what
 * leaves the page without a link. */
export function useLeaving(): Unsaved["leaving"] {
  return useUnsavedContext().leaving;
}

export function UnsavedAnswers({ children }: { children: ReactNode }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [waiting, setWaiting] = useState<{ leave: () => void } | null>(null);
  const latestStay = useRef<() => void>(undefined);
  const [context] = useState<Unsaved>(() => {
    const forms = unsavedForms(() => {
      // Saved, or left, while the question was open: there is nothing to ask about any more.
      dialog.current?.close();
      latestStay.current?.();
    });
    const leaving = (leave: () => void) => (forms.isAny() ? setWaiting({ leave }) : leave());
    return { forms, leaving };
  });
  // A change after ? or # keeps the page, and what was typed.
  const blocker = useBlocker(
    ({ currentLocation, nextLocation }) =>
      context.forms.isAny() && currentLocation.pathname !== nextLocation.pathname,
  );

  const stay = () => {
    setWaiting(null);
    blocker.reset?.();
  };
  useEffect(() => {
    latestStay.current = stay;
  });
  const leave = () => {
    dialog.current?.close(); // now: later it would take the focus from the next page
    setWaiting(null);
    if (waiting) waiting.leave();
    else blocker.proceed?.();
  };
  return (
    <UnsavedContext value={context}>
      {children}
      <Question
        ref={dialog}
        asking={waiting !== null || blocker.state === "blocked"}
        onStay={stay}
        onLeave={leave}
      />
    </UnsavedContext>
  );
}

interface QuestionProps {
  ref: RefObject<HTMLDialogElement | null>;
  asking: boolean;
  onStay: () => void;
  onLeave: () => void;
}

/** Always there, as closing a dialog gives the focus back to where it was. */
function Question({ ref, asking, onStay, onLeave }: QuestionProps) {
  const heading = useId();
  useEffect(() => {
    if (asking) ref.current?.showModal();
    else ref.current?.close();
  }, [asking, ref]);
  return (
    <dialog
      ref={ref}
      aria-labelledby={heading}
      onCancel={(event) => {
        event.preventDefault();
        onStay();
      }}
      className="m-auto max-w-sm rounded-xl border border-slate-200 bg-white p-6 shadow-lg backdrop:bg-slate-900/40"
    >
      <h2 id={heading} className="mb-2 text-lg font-semibold text-slate-900">
        Leave without saving?
      </h2>
      <p className="mb-4 text-sm text-slate-700">Your answers on this page will be lost.</p>
      <div className="flex flex-wrap gap-3">
        <Button onClick={onStay}>Stay on this page</Button>
        <Button look="danger" onClick={onLeave}>
          Leave
        </Button>
      </div>
    </dialog>
  );
}
