import { useQueryClient } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { getGetAccountQueryKey, useDeleteAccount, useGetAccount } from "../../api/generated";
import type { AccountOut } from "../../api/generated/model";
import { monthAndYear, shortDay } from "../../dates";
import { useNamedInAddress } from "../../focus";
import { PROVE_WHO_YOU_ARE, SignOutForm } from "../../signIn";
import { useTypedText } from "../../TypedForm";
import {
  Button,
  buttonClass,
  Card,
  ErrorMessage,
  Form,
  Loaded,
  Page,
  TextField,
  Working,
} from "../../ui";
import { deletedPage } from "./AccountDeleted";
import { AllowanceUse } from "./AllowanceUse";
import { Assistants } from "./Assistants";

/** "Your account": the one page that someone whose email Waystack refuses still opens. */
export function Account() {
  const account = useGetAccount();
  return (
    <Page title="Your account">
      <Loaded query={account}>{(data) => <Shown account={data} />}</Loaded>
    </Page>
  );
}

const text = "mb-4 max-w-2xl text-sm text-slate-700";

function Shown({ account }: { account: AccountOut }) {
  const { email_refusal, since, ai_allowance } = account;
  const signsIn = since !== null; // nobody does in local mode
  return (
    <>
      {email_refusal && <OnlyThisPage refusal={email_refusal} />}
      <Card title="Your account">
        <dl className="grid gap-x-6 gap-y-2 text-sm sm:grid-cols-[auto_1fr]">
          <Fact name="Name">{account.display_name}</Fact>
          {account.email && <Fact name="Email">{account.email}</Fact>}
          {since && <Fact name="Since">{shortDay(since)}</Fact>}
        </dl>
        {/* The header, which has the usual one, is not there. */}
        {email_refusal && (
          <div className="mt-4">
            <SignOutForm>Sign out</SignOutForm>
          </div>
        )}
      </Card>
      {ai_allowance.length > 0 && !email_refusal && (
        <Card title="AI allowance" id="ai-allowance">
          <div className="flex flex-col gap-3">
            <AllowanceUse periods={ai_allowance} />
          </div>
        </Card>
      )}
      {signsIn && <Assistants />}
      {signsIn && (
        <Card title="Sign out everywhere" id="sessions">
          <p className={text}>
            This ends Waystack in every browser where you are signed in, this one included. Use it
            when you lost a device or forgot to sign out somewhere. The sign-in service may still
            know you in another browser, which can then open Waystack again without a password.
          </p>
          <SignOutForm ends="everywhere">Sign out everywhere</SignOutForm>
        </Card>
      )}
      <Card title="Download your data" id="download">
        <p className={text}>
          One file with everything Waystack holds about you: your skill profile, goals, every
          version of your paths, your evidence with its reviews,{" "}
          {signsIn && "your connected assistants, "}and your AI use. It is a JSON file, which any
          text editor opens. It is made when you ask for it, and Waystack keeps no copy.
        </p>
        <a href="/account/export" download className={`inline-block ${buttonClass()}`}>
          Download my data
        </a>
      </Card>
      <Deletion account={account} signsIn={signsIn} />
    </>
  );
}

function Fact({ name, children }: { name: string; children: ReactNode }) {
  return (
    <>
      <dt className="text-slate-500">{name}</dt>
      <dd className="min-w-0 font-medium wrap-anywhere text-slate-900">{children}</dd>
    </>
  );
}

function OnlyThisPage({ refusal }: { refusal: NonNullable<AccountOut["email_refusal"]> }) {
  return (
    <div className="rounded-md border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-900">
      <p>
        {refusal === "temporary"
          ? "Your sign-in now uses a temporary email address, which Waystack does not accept, so only this page opens."
          : "Your sign-in has no verified email address any more, so only this page opens."}
      </p>
      <p className="mt-1">
        To use Waystack again, set a verified address you will keep at the sign-in service, then
        sign in again. Until then you can still download your data or delete it here.
      </p>
    </div>
  );
}

function Deletion({ account, signsIn }: { account: AccountOut; signsIn: boolean }) {
  const { display_name, usage_kept_until, deletion } = account;
  const queries = useQueryClient();
  const { around, look, saved } = useTypedText();
  const remove = useDeleteAccount({
    mutation: {
      onSuccess: ({ sign_in_account }) => {
        saved();
        const page = deletedPage(sign_in_account).slice(1);
        window.location.replace(`${import.meta.env.BASE_URL}${page}`);
        // Under way until the browser has left, or `App` would open the start page instead.
        return new Promise(() => {});
      },
      // The new sign-in is too long ago by now: the page then offers another one.
      onError: () => queries.invalidateQueries({ queryKey: getGetAccountQueryKey() }),
    },
  });
  const card = useNamedInAddress<HTMLDivElement>("delete");
  const strong = "font-semibold text-slate-900";
  return (
    <div id="delete" ref={card}>
      <Card title={signsIn ? "Delete your account" : "Delete this profile"}>
        <div className="mb-4 max-w-2xl space-y-2 text-sm text-slate-700">
          <p>
            This deletes everything of{" "}
            <strong className={`${strong} wrap-anywhere`}>{display_name}</strong> at once: the skill
            profile, custom skills, roadmaps, paths{signsIn ? ", " : " and "}evidence
            {signsIn &&
              ", the list of your connected assistants, and your account at the sign-in service"}
            . <strong className={strong}>Nobody can bring it back.</strong> Download your data first
            if you may want it later.
          </p>
          <p>
            What was already sent out for your AI and search results is not deleted by this: goals,
            evidence and descriptions at the AI providers, and search terms at Tavily. Their own
            rules say how long they keep it.
          </p>
          {signsIn && (
            <p>
              Encrypted backups and the sign-in service's own logs hold traces for up to 30 days. A
              note of which sign-in account was deleted stays for up to ten weeks, backups included,
              also in a copy outside our server, so that no restored backup brings you back. The
              cost of the AI calls made for you stays in the site's total, without your name.
            </p>
          )}
          {usage_kept_until && (
            <p>
              If you used AI this month, Waystack keeps a coded fingerprint of each email address
              you used it with, which does not show the address, with the cost of those calls until
              the end of {monthAndYear(usage_kept_until)} (UTC); backups can hold it for up to 30
              days more. So signing up again with the same address does not give a new AI allowance.
            </p>
          )}
        </div>
        {deletion.new_sign_in_needed ? (
          <>
            <ErrorMessage error={remove.error} />
            <p className={text}>
              First sign in again, so that nobody else at your computer can delete your account. You
              then have {deletion.minutes_after_sign_in} minutes to delete it here.
            </p>
            <a href={PROVE_WHO_YOU_ARE} className={`inline-block ${buttonClass("secondary")}`}>
              Sign in again to delete
            </a>
          </>
        ) : (
          <div ref={around} onInput={look}>
            <Form
              onSubmit={({ confirmation = "" }) => remove.mutate({ data: { confirmation } })}
              error={remove.error}
              busy={remove.isPending}
              className="flex flex-wrap items-end gap-3"
            >
              <TextField
                label={`Type “${deletion.confirmation}” to confirm`}
                name="confirmation"
                required
                maxLength={100}
                autoComplete="off"
                autoCapitalize="none"
                spellCheck={false}
              />
              <Button type="submit" look="danger">
                {signsIn ? "Delete my account" : "Delete this profile"}
              </Button>
              {remove.isPending && <Working>Deleting…</Working>}
            </Form>
          </div>
        )}
      </Card>
    </div>
  );
}
