import { MutationObserver, QueryObserver } from "@tanstack/react-query";
import { afterEach, expect, test } from "vitest";
import { ApiError } from "./client";
import { getGetSessionQueryKey } from "./generated";
import { queryClient } from "./queryClient";

afterEach(() => queryClient.clear());

function failing(kind: string, status: number) {
  return () =>
    Promise.reject(
      new ApiError(status, { type: `urn:waystack:problem:${kind}`, title: "", status }),
    );
}

test("after a change, what is on screen is read again before the change counts as done", async () => {
  let stored = "old";
  const path = new QueryObserver(queryClient, {
    queryKey: ["path"],
    queryFn: () => Promise.resolve(stored),
  });
  const leave = path.subscribe(() => {});
  await path.refetch();

  const change = new MutationObserver(queryClient, {
    mutationFn: () => {
      stored = "new";
      return Promise.resolve();
    },
  });
  await change.mutate();

  expect(path.getCurrentResult().data).toBe("new");
  leave();
});

test.each(["not-signed-in", "invalid-csrf-token"])(
  "%s makes the website ask again who is signed in",
  async (kind) => {
    queryClient.setQueryData(getGetSessionQueryKey(), {
      mode: "local",
      csrf_token: "old",
      opens: "everything",
      developer: null,
    });

    await queryClient.fetchQuery({ queryKey: ["x"], queryFn: failing(kind, 403) }).catch(() => {});

    expect(queryClient.getQueryState(getGetSessionQueryKey())?.isInvalidated).toBe(true);
  },
);
