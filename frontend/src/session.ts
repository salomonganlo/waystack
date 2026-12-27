/** Who is signed in. `App` reads it before any page shows; pages use `useSession()`. */

import { queryOptions } from "@tanstack/react-query";
import { createContext, useContext } from "react";
import { setCsrfToken } from "./api/client";
import { getGetSessionQueryKey, getSession } from "./api/generated";
import type { SessionOut } from "./api/generated/model";

export const sessionQuery = queryOptions({
  queryKey: getGetSessionQueryKey(),
  queryFn: async ({ signal }) => {
    const session = await getSession({ signal });
    setCsrfToken(session.csrf_token);
    return session;
  },
});

export const SessionContext = createContext<SessionOut | null>(null);

export function useSession(): SessionOut {
  const session = useContext(SessionContext);
  if (session === null) throw new Error("useSession() outside <App>");
  return session;
}
