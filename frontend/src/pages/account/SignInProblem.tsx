import { Link, useParams } from "react-router";
import { useSession } from "../../session";
import { SIGN_IN, SignOutForm, type SignOutFormProps } from "../../signIn";
import { buttonClass, Page } from "../../ui";
import { NotFound } from "../NotFound";

interface Problem {
  title: string;
  text: string;
  /** What the button to a new sign-in says. Without one it offers to leave the sign-in service
   * too: else that signs the same person in again. */
  action?: string;
  /** The sign-out that was refused: its button sends it again. */
  signOut?: SignOutFormProps["ends"];
}

const SIGN_OUT_REFUSED = {
  title: "You were not signed out",
  text: "The page you came from was out of date, for example because you signed in or out in another tab since. So nothing was changed: please try again here.",
};

/** What happened and what to do, by the names and in the words of `app/api/accounts.py`. */
const PROBLEMS: Readonly<Record<string, Problem>> = {
  expired: {
    title: "This sign-in is no longer valid",
    text: "It took too long, was already used, or was started in another browser or tab. Nothing went wrong with your account: start again.",
    action: "Sign in again",
  },
  cancelled: {
    title: "You are not signed in",
    text: "The sign-in was cancelled or did not finish. You can start again whenever you like.",
    action: "Sign in again",
  },
  unavailable: {
    title: "Signing in does not work right now",
    text: "The sign-in service does not answer as it should. Your data is safe: please try again in a few minutes.",
    action: "Try again",
  },
  "no-verified-email": {
    title: "Waystack needs a verified email",
    text: "The account you signed in with has no verified email address, so no Waystack account was opened. Verify an email address with the service you used, or sign in with an email address and a password, and confirm the code we send you.",
  },
  "temporary-email": {
    title: "Waystack does not accept temporary email addresses",
    text: "The address you signed in with is from a temporary-email service. Sign in with an address you will keep: we write to it only about your account.",
  },
  "account-deleted": {
    title: "This account was deleted",
    text: "Its data is gone from Waystack for good. If you can still sign in with it at the sign-in service, that service is still removing it, which can take a few hours. After that you can sign up again, with the same email address too, and start with an empty profile.",
  },
  "still-signed-in-there": {
    title: "You are signed out of Waystack",
    text: "The sign-in service does not answer, so you may still be signed in there. On a shared computer, close the browser, or sign out again in a few minutes.",
  },
  "sign-out-refused": { ...SIGN_OUT_REFUSED, signOut: "here" },
  "sign-out-everywhere-refused": { ...SIGN_OUT_REFUSED, signOut: "everywhere" },
};

/** A sign-in or sign-out that did not work. FastAPI sends the browser here. */
export function SignInProblem() {
  const { mode } = useSession();
  const { name = "" } = useParams();
  const problem = Object.hasOwn(PROBLEMS, name) ? PROBLEMS[name] : undefined;
  if (mode !== "hosted" || problem === undefined) return <NotFound />;
  const { title, text, action, signOut } = problem;
  return (
    <Page title={title}>
      <section className="space-y-4 rounded-xl border border-slate-200 bg-white p-6 shadow-sm">
        <h2 className="text-lg font-semibold text-slate-900">{title}</h2>
        <p role="alert" className="max-w-2xl text-slate-700">
          {text}
        </p>
        <div className="flex flex-wrap items-center gap-3">
          {action ? (
            <a href={SIGN_IN} className={`inline-block ${buttonClass()}`}>
              {action}
            </a>
          ) : (
            <SignOutForm look="primary" ends={signOut}>
              {signOut === undefined
                ? "Sign out and use another account"
                : signOut === "here"
                  ? "Sign out"
                  : "Sign out everywhere"}
            </SignOutForm>
          )}
          <Link to="/" className="text-sm font-medium text-indigo-700 hover:underline">
            Back to the start page
          </Link>
        </div>
      </section>
    </Page>
  );
}
