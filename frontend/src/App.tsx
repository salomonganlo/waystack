import { useIsMutating, useQuery } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { Navigate, Outlet, useLocation } from "react-router";
import { getDeleteAccountMutationKey } from "./api/generated";
import type { SessionOut } from "./api/generated/model";
import { Layout } from "./layout/Layout";
import { SiteHeader } from "./layout/SiteHeader";
import { opensForEveryone } from "./pages/account/routes";
import { Picker } from "./pages/Picker";
import { Start } from "./pages/Start";
import { SessionContext, sessionQuery } from "./session";
import { Loaded, Working } from "./ui";
import { UnsavedAnswers } from "./unsaved";

/** Around every page: who is signed in decides what can be shown. */
export function App() {
  const session = useQuery(sessionQuery);
  if (session.data === undefined) {
    return (
      <Layout>
        <Loaded query={session}>{() => null}</Loaded>
      </Layout>
    );
  }
  return <SignedInAs session={session.data} />;
}

/** When someone else is signed in than when the site was opened (they switched, here or in another
 * tab, or their session ended), the site is loaded again from its start. Everything the page
 * holds of the developer before goes with it: data, notices, what was typed, and answers still
 * under way (#207). */
function SignedInAs({ session }: { session: SessionOut }) {
  const now = `${session.opens} ${session.developer?.id}`;
  const [atFirst] = useState(now);
  const changed = now !== atFirst;
  // A deletion ends the session before it is answered, and then opens a page of its own.
  const deleting = useIsMutating({ mutationKey: getDeleteAccountMutationKey() }) > 0;
  useEffect(() => {
    if (changed && !deleting) window.location.assign(import.meta.env.BASE_URL);
  }, [changed, deleting]);
  if (changed) {
    return (
      <Layout>
        <Working />
      </Layout>
    );
  }
  return (
    <SessionContext value={session}>
      <UnsavedAnswers>
        <Layout header={session.opens === "everything" && <SiteHeader />}>
          <Opened session={session} />
        </Layout>
      </UnsavedAnswers>
    </SessionContext>
  );
}

function Opened({ session }: { session: SessionOut }) {
  const { pathname } = useLocation();
  if (opensForEveryone(pathname)) return <Outlet key={pathname} />;
  if (session.opens === "nothing") return session.mode === "hosted" ? <Start /> : <Picker />;
  if (session.opens === "account" && pathname !== "/account") {
    return <Navigate to="/account" replace />;
  }
  // Another address is another page, also when the same component shows it (two roadmaps): nothing
  // of the one before stays, and its late notices are dropped (`notices.tsx`).
  return <Outlet key={pathname} />;
}
