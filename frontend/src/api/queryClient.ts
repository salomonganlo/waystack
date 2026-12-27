import { type Mutation, MutationCache, QueryCache, QueryClient } from "@tanstack/react-query";
import { ApiError } from "./client";
import { getGetSessionQueryKey } from "./generated";

const SESSION_IS_OLD = new Set(["not-signed-in", "invalid-csrf-token"]);

/** Ask again who is signed in when an answer says that what we know is old: signed out in another
 * tab, or a session that ended. */
function checkSession(error: Error): void {
  if (error instanceof ApiError && SESSION_IS_OLD.has(error.kind)) {
    void queryClient.invalidateQueries({ queryKey: getGetSessionQueryKey() });
  }
}

const isWorthRetrying = (error: Error) =>
  !(error instanceof ApiError) || error.status === 0 || error.status >= 500;

const whenAnswered = new WeakMap<object, () => void>();

/** Runs `then` as soon as Waystack has made the change that `change` sends. The `onSuccess` of a
 * mutation itself comes only when everything is read again, which can take long. */
export function onceAnswered(change: () => void, then: () => void): void {
  const mutations = queryClient.getMutationCache();
  const before = new Set<Mutation>(mutations.getAll());
  change();
  for (const mutation of mutations.getAll()) {
    if (!before.has(mutation)) whenAnswered.set(mutation, then);
  }
}

export const queryClient = new QueryClient({
  queryCache: new QueryCache({ onError: checkSession }),
  mutationCache: new MutationCache({
    onError: checkSession,
    // One change can touch the profile, the gap, the path and the header, so after each one
    // everything on screen is read again. The mutation is pending until then, and an answer that
    // was under way can't replace a newer one.
    onSuccess: (_data, _variables, _result, mutation) => {
      whenAnswered.get(mutation)?.();
      return queryClient.invalidateQueries();
    },
  }),
  defaultOptions: {
    // "always": the app may run on this very computer, which needs no network.
    queries: {
      networkMode: "always",
      retry: (failures, error) => failures < 2 && isWorthRetrying(error),
    },
    mutations: { networkMode: "always" },
  },
});
