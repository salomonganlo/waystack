/** Signing in and out on the hosted site. FastAPI does both, at its own addresses, because the
 * browser has to go to the sign-in service. `website=1` brings it back to this website. */

import { type ReactNode, type SubmitEvent, useRef } from "react";
import { useSession } from "./session";
import { type ButtonLook, buttonClass } from "./ui";

export const SIGN_IN = "/auth/login?website=1";
/** The same, but the service asks again who it is, and "Your account" opens then. */
export const PROVE_WHO_YOU_ARE = `${SIGN_IN}&prove=1`;

const ENDS = {
  /** The session of this browser; it works without one too. */
  here: "/auth/logout",
  /** Every session of the developer. */
  everywhere: "/account/sign-out-everywhere",
};

export interface SignOutFormProps {
  ends?: keyof typeof ENDS;
  look?: ButtonLook;
  children: ReactNode;
}

/** A plain form, not a request of the page: its answer sends the browser on. It is sent once: a
 * second click would come from a session that has ended, and be refused. */
export function SignOutForm({ ends = "here", look = "secondary", children }: SignOutFormProps) {
  const { csrf_token } = useSession();
  const sent = useRef(false);
  const release = () => {
    sent.current = false;
  };
  const sendOnce = (event: SubmitEvent) => {
    if (sent.current) {
      event.preventDefault();
      return;
    }
    sent.current = true;
    // It works again when the developer stays for unsaved answers, or comes back to this page.
    const leaving = (question: BeforeUnloadEvent) => {
      setTimeout(() => question.defaultPrevented && release());
    };
    window.addEventListener("beforeunload", leaving, { once: true });
    window.addEventListener("pagehide", release, { once: true });
  };
  return (
    <form method="post" action={`${ENDS[ends]}?website=1`} onSubmit={sendOnce}>
      <input type="hidden" name="csrf_token" value={csrf_token} />
      <button type="submit" className={buttonClass(look)}>
        {children}
      </button>
    </form>
  );
}
