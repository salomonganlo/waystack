import type { RouteObject } from "react-router";
import { Account } from "./Account";
import { AccountDeleted } from "./AccountDeleted";
import { SignInProblem } from "./SignInProblem";

/** "Your account", also for someone who may open nothing else, and the pages FastAPI sends the
 * browser to after a sign-in that did not work (`app/api/accounts.py`). */
export const accountRoutes: RouteObject[] = [
  { path: "account", element: <Account /> },
  { path: "account-deleted/:outcome", element: <AccountDeleted /> },
  { path: "sign-in-problem/:name", element: <SignInProblem /> },
];

/** Whether the page at this address needs nobody signed in. */
export function opensForEveryone(pathname: string): boolean {
  return /^\/(account-deleted|sign-in-problem)\//.test(pathname);
}
