/** The notice slot at the top of every page. It shows one notice, for one page: opening another
 * page drops it. Leaving a developer loads the site again (`App`), so none outlives them (#207). */

import {
  createContext,
  type ReactNode,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
} from "react";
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

const NotifyContext = createContext<Notify | null>(null);
const ShownContext = createContext<Notice | null>(null);

/** `notify(notice)` shows it on this page, in place of any other; `notify(null)` clears the slot.
 * `notify(notice, "/roadmaps/3")` before going there shows it on that page. */
export function useNotify(): Notify {
  const notify = useContext(NotifyContext);
  if (notify === null) throw new Error("useNotify() outside <Notices>");
  return notify;
}

export function Notices({ children }: { children: ReactNode }) {
  const { pathname } = useLocation();
  const [kept, setKept] = useState<{ notice: Notice; page: string } | null>(null);
  const notify = useCallback<Notify>(
    (notice, page = pathname) => setKept(notice && { notice, page }),
    [pathname],
  );
  useEffect(() => {
    setKept((now) => (now?.page === pathname ? now : null));
  }, [pathname]);
  const shown = useMemo(() => (kept?.page === pathname ? kept.notice : null), [kept, pathname]);
  return (
    <NotifyContext value={notify}>
      <ShownContext value={shown}>{children}</ShownContext>
    </NotifyContext>
  );
}

const TONES = {
  warning: "border-amber-300 bg-amber-50 text-amber-900",
  info: "border-sky-300 bg-sky-50 text-sky-900",
  error: "border-red-200 bg-red-50 text-red-800",
};

/** Always on the page, so that a screen reader says what appears in it. */
export function NoticeSlot() {
  const notice = useContext(ShownContext);
  return (
    <div
      role="status"
      aria-live="polite"
      className={`rounded-lg border px-4 py-3 text-sm empty:hidden ${TONES[notice?.tone ?? "info"]}`}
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
