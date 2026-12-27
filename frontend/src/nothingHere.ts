import type { UseQueryResult } from "@tanstack/react-query";
import { useState } from "react";
import type { ApiError } from "./api/client";

/** Whether the last answer was the expected "there is none", which the API says with a 404 of this
 * `kind`. While the query is read again it forgets that answer, as it has no data to keep: this
 * does not, so the page stays as it is until another answer is there. */
export function useNothingHere(query: UseQueryResult<unknown, ApiError>, kind: string): boolean {
  const [nothing, setNothing] = useState(false);
  const now = query.isPending ? nothing : query.error?.kind === kind;
  if (now !== nothing) setNothing(now);
  return now;
}
