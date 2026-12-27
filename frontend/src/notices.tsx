/** The notice slot at the top of every page. It shows one notice, for one page: opening another
 * page drops it. Leaving a developer loads the site again (`App`), so none outlives them (#207). */

import { createContext, type ReactNode, useCallback, useContext, useReducer } from "react";
import { Link, useLocation } from "react-router";
import type { AiUnavailable, ModelSwitchOut } from "./api/generated/model";

export interface Notice {
  tone: "warning" | "info" | "error";
  title?: string;
  text: string;
  link?: { to: string; text: string };
}

/** The part every answer with AI in it has. */
interface AiAnswer {
  ai_unavailable?: AiUnavailable | null;
  model_switch?: ModelSwitchOut | null;
}

/** What to say about the AI's part in an answer; null when it went as usual. */
export function aiNotice({ ai_unavailable, model_switch }: AiAnswer): Notice | null {
  if (ai_unavailable) {
    return {
      tone: "warning",
      title: "AI is unavailable right now — showing a standard result.",
      text: ai_unavailable.reason ? `Reason: ${ai_unavailable.reason}.` : "",
    };
  }
  if (model_switch) {
    return {
      tone: "info",
      text: model_switch.message,
      link: { to: "/profile?open=model#model-picker", text: "Change it in your profile" },
    };
  }
  return null;
}

type Notify = (notice: Notice | null, page?: string) => void;

interface Slot {
  page: string;
  /** Counts the pages opened, so that an answer knows whether its page is still the open one. */
  visit: number;
  kept: { notice: Notice; page: string } | null;
}

type SlotChange =
  | { type: "opened"; page: string }
  | { type: "notified"; notice: Notice | null; page?: string; from: number };

export function slotReducer(slot: Slot, change: SlotChange): Slot {
  if (change.type === "opened") {
    const kept = slot.kept?.page === change.page ? slot.kept : null;
    return { page: change.page, visit: slot.visit + 1, kept };
  }
  const { notice, page = slot.page, from } = change;
  const late = from !== slot.visit;
  // The page that sends it was left meanwhile: its notice is only for the page it names.
  if (late && change.page !== slot.page) return slot;
  return { ...slot, kept: notice && { notice, page } };
}

const NotifyContext = createContext<Notify | null>(null);
const ShownContext = createContext<Notice | null>(null);

/** `notify(notice)` shows it on this page, in place of any other; `notify(null)` clears the slot.
 * `notify(notice, "/roadmaps/3")` before going there shows it on that page. From a page that
 * was left it does nothing: `App` gives each address a page of its own. What stays between pages,
 * such as the header, notifies on the page that is open. */
export function useNotify(): Notify {
  const notify = useContext(NotifyContext);
  if (notify === null) throw new Error("useNotify() outside <Notices>");
  return notify;
}

export function Notices({ children }: { children: ReactNode }) {
  const { pathname } = useLocation();
  const [slot, change] = useReducer(slotReducer, { page: pathname, visit: 0, kept: null });
  // While rendering and not in an effect, so that the new page already notifies for itself.
  if (slot.page !== pathname) change({ type: "opened", page: pathname });
  const { visit, kept } = slot;
  const notify = useCallback<Notify>(
    (notice, page) => change({ type: "notified", notice, page, from: visit }),
    [visit],
  );
  return (
    <NotifyContext value={notify}>
      <ShownContext value={kept?.page === slot.page ? kept.notice : null}>{children}</ShownContext>
    </NotifyContext>
  );
}

const TONES = {
  warning: "border-amber-300 bg-amber-50 text-amber-900",
  info: "border-sky-300 bg-sky-50 text-sky-900",
  error: "border-red-200 bg-red-50 text-red-800",
};

/** Always there for a screen reader (`sr-only` and not hidden), so that it says what appears. */
export function NoticeSlot() {
  const notice = useContext(ShownContext);
  return (
    <div
      role="status"
      aria-live="polite"
      className={`rounded-lg border px-4 py-3 text-sm empty:sr-only ${TONES[notice?.tone ?? "info"]}`}
    >
      {notice && (
        <>
          {notice.title && <strong className="font-semibold">{notice.title} </strong>}
          {notice.text}
          {notice.link && (
            <>
              {" "}
              <Link to={notice.link.to} className="font-medium underline">
                {notice.link.text}
              </Link>
              .
            </>
          )}
        </>
      )}
    </div>
  );
}
