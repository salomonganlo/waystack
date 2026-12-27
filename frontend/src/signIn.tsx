/** Signing in and out on the hosted site. FastAPI does both, at its own addresses, because the
 * browser has to go to the sign-in service. `website=1` brings it back to this website. */

import type { ReactNode } from "react";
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

/** A plain form, not a request of the page: its answer sends the browser on. */
export function SignOutForm({ ends = "here", look = "secondary", children }: SignOutFormProps) {
  const { csrf_token } = useSession();
  return (
    <form method="post" action={`${ENDS[ends]}?website=1`}>
      <input type="hidden" name="csrf_token" value={csrf_token} />
      <button type="submit" className={buttonClass(look)}>
        {children}
      </button>
    </form>
  );
}
