import { SIGN_IN } from "../signIn";
import { buttonClass, muted, Page } from "../ui";

/** The hosted site's page for someone who is not signed in. */
export function Start() {
  return (
    <Page>
      <section className="space-y-4 rounded-xl border border-slate-200 bg-white p-6 shadow-sm">
        <h2 className="text-2xl font-semibold tracking-tight text-slate-900">
          Learn an unfamiliar stack, step by step
        </h2>
        <p className="max-w-2xl text-slate-700">
          Tell Waystack what you already know and where you want to go: a role, a project or a new
          stack. It finds the skills you are missing, puts them in order, and keeps the path up to
          date as you learn.
        </p>
        <p>
          <a href={SIGN_IN} className={`inline-block ${buttonClass()}`}>
            Sign in
          </a>
        </p>
        <p className={muted}>
          New here? The same button creates your account. Use GitHub, Google, or your email and a
          password.
        </p>
      </section>
    </Page>
  );
}
