/** The AI's part of a path version: its step text, resources and summary. It is paid work, so it is
 * asked for once per version, and after a failure only when the developer asks. The server has the
 * last word on what is paid for (D47, D57). */

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef } from "react";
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
  ask: () => void;
}

export function useEnrichment(roadmapId: number, path: PathOut): Enrichment {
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
    if (move !== "ask" || askedByItself.current === version) return;
    askedByItself.current = version;
    mutate(version);
  }, [move, version, mutate]);

  usePathNotice(path, move === "offer" || move === "give up" || move === "nothing");

  return {
    move,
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
