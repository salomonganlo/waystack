/** One request at a time from one form or group of buttons.
 *
 * A mutation's `isPending` is only known after the next render, and a second click can come before
 * it. So this asks the mutations themselves, which are pending as soon as they are sent. */

import { type Mutation, useQueryClient } from "@tanstack/react-query";
import { createContext, type ReactNode, useCallback, useContext, useRef } from "react";

type Send = (action: () => void) => void;

const SendContext = createContext<Send | null>(null);

/** Runs an action, unless a request that an earlier one sent is still under way. An action that
 * sends nothing holds nothing. */
function useNewSend(): Send {
  const mutations = useQueryClient().getMutationCache();
  const sent = useRef<Mutation[]>([]);
  return useCallback(
    (action) => {
      if (sent.current.some(({ state }) => state.status === "pending")) return;
      const before = new Set(mutations.getAll());
      action();
      sent.current = mutations.getAll().filter((mutation) => !before.has(mutation));
    },
    [mutations],
  );
}

/** That of the form or group around it, else one of its own. */
export function useSend(): Send {
  const own = useNewSend();
  return useContext(SendContext) ?? own;
}

/** The buttons in it send one request at a time together. Every `Form` is one. */
export function OneRequest({ children }: { children: ReactNode }) {
  return <SendContext value={useNewSend()}>{children}</SendContext>;
}
