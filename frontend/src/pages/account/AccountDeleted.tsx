import { Link, Navigate, useParams } from "react-router";
import { DeletionOutSignInAccount } from "../../api/generated/model";
import { useSession } from "../../session";
import { buttonClass, Page } from "../../ui";
import { NotFound } from "../NotFound";

const OUTCOMES = Object.values(DeletionOutSignInAccount);

/** The address of the page that says so, for what became of the sign-in account. */
export function deletedPage(outcome: DeletionOutSignInAccount): string {
  return `/account-deleted/${outcome.replace(" ", "-")}`;
}

/** After a deletion: nobody is signed in any more. The page is loaded anew, so it holds nothing
 * of the person who left. */
export function AccountDeleted() {
  const { opens } = useSession();
  const { outcome: named } = useParams();
  const outcome = OUTCOMES.find((known) => known.replace(" ", "-") === named);
  if (outcome === undefined) return <NotFound />;
  // Back to this address once someone is signed in: nothing of theirs is deleted.
  if (opens !== "nothing") return <Navigate to="/account" replace />;
  return (
    <Page title="Your data is deleted">
      <section
        role="status"
        className="space-y-4 rounded-xl border border-slate-200 bg-white p-6 shadow-sm"
      >
        <h2 className="text-lg font-semibold text-slate-900">Your data is deleted</h2>
        <p className="max-w-2xl text-slate-700">
          {outcome === "none" && "The profile and everything in it are gone from this Waystack."}
          {outcome === "deleted" &&
            "Everything you had in Waystack is gone, and so is your account at the sign-in service."}
          {outcome === "being deleted" && (
            <>
              Everything you had in Waystack is gone.{" "}
              <strong className="font-semibold text-slate-900">
                Your sign-in account is still being removed:
              </strong>{" "}
              the sign-in service does not answer as it should right now. Waystack goes on trying by
              itself, and you don't have to do anything. Until it is done, that account opens
              nothing here.
            </>
          )}
        </p>
        {outcome !== "none" && (
          <p className="max-w-2xl text-sm text-slate-700">
            If you used AI this month, the fingerprint of your email address that “Your account”
            told you about stays until the month ends (UTC), and up to 30 days more in backups.
          </p>
        )}
        <p>
          <Link to="/" className={`inline-block ${buttonClass("secondary")}`}>
            {outcome === "none" ? "Choose another profile" : "To the start page"}
          </Link>
        </p>
      </section>
    </Page>
  );
}
