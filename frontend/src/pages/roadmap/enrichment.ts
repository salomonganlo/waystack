/** The AI's part of a path version: its step text, resources and summary. It is paid work, so it is
 * asked for once per version, and after a failure only when the developer asks. The server has the
 * last word on what is paid for (D47, D57). */

import { useIsMutating, useMutation, useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError } from "../../api/client";
import { enrichPath } from "../../api/generated";
import type { EnrichmentState, PathOut } from "../../api/generated/model";
import { aiNotice, useNotify } from "../../notices";

export type Move = "ask" | "wait" | "offer" | "give up" | "nothing";

/** What to do for the path version on screen. `asked`: this page asked for it already. `asking`: a
 * request of this page is under way, for this version or an earlier one. */
export function nextMove(
  state: EnrichmentState,
  { asked, asking }: { asked: boolean; asking: boolean },
): Move {
  if (state === "done") return "nothing";
  if (state === "used up") return "give up";
  if (state === "running" || asking) return "wait";
  return asked ? "offer" : "ask";
}

export interface Enrichment {
  move: Move;
  /** The last request got no answer. */
  lost: boolean;
  /** A change under way can make another path version, so nothing is asked for this one. */
  held: boolean;
  ask: () => void;
}

/** Whether the market or the product needs are being checked. Their answer can change the order,
 * which makes a new path version: text written before it would be paid for twice. */
export function useChecking(first: boolean) {
  const [checking, setChecking] = useState(first);
  // The state is known after the next render, and an effect of this one may ask before it.
  const now = useRef(first);
  const onChecking = useCallback((is: boolean) => {
    now.current = is;
    setChecking(is);
  }, []);
  return { checking, now, onChecking };
}

export function useEnrichment(
  roadmapId: number,
  path: PathOut,
  { checking, now }: Pick<ReturnType<typeof useChecking>, "checking" | "now">,
): Enrichment {
  const changing = useIsMutating({
    predicate: ({ state }) =>
      (state.variables as { roadmapId?: number } | undefined)?.roadmapId === roadmapId,
  });
  const held = checking || changing > 0;
  const notify = useNotify();
  const queries = useQueryClient();
  const askedByItself = useRef<number | null>(null);
  // The answer is not shown itself: the path is read again, so an old answer can't hide a newer path.
  const request = useMutation({
    mutationFn: (_version: number) => enrichPath(roadmapId),
    onSuccess: (answer) => {
      const notice = aiNotice(answer);
      if (notice) notify(notice);
    },
    onError: (error) => {
      if (isRunning(error)) askedByItself.current = null; // another request has it: ask after it
      return queries.invalidateQueries();
    },
  });
  const { mutate, variables, error, isPending } = request;
  const { version } = path;
  const refused = isRunning(error);
  const move = nextMove(path.enrichment, {
    asked: variables === version && !refused,
    asking: isPending,
  });

  useEffect(() => {
    if (held || now.current) return;
    if (move !== "ask" || askedByItself.current === version) return;
    askedByItself.current = version;
    mutate(version);
  }, [held, now, move, version, mutate]);

  usePathNotice(path, move === "offer" || move === "give up" || move === "nothing");

  return {
    move,
    held,
    lost: error !== null && !refused && variables === version,
    ask: () => mutate(version),
  };
}

const isRunning = (error: Error | null) =>
  error instanceof ApiError && error.kind === "enrichment-running";

/** Shows why the goal or the path is a fixed fallback, and drops that once it is not any more. While
 * the AI still writes (not `settled`), a path without a reason is no news. */
function usePathNotice(path: PathOut, settled: boolean): void {
  const notify = useNotify();
  const shown = useRef<string | null>(null);
  const failed = path.ai_unavailable !== null;
  const reason = path.ai_unavailable?.reason ?? null;
  useEffect(() => {
    const now = failed ? `failed: ${reason}` : null;
    if (now === shown.current || (now === null && !settled)) return;
    shown.current = now;
    notify(aiNotice({ ai_unavailable: failed ? { reason } : null }));
  }, [failed, reason, settled, notify]);
}
