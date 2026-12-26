import { afterEach, expect, test, vi } from "vitest";
import { ApiError, request, setCsrfToken } from "./client";

afterEach(() => vi.unstubAllGlobals());

/** Stands in for the server; returns the calls it got. */
function answerWith(answer: () => Response | Promise<Response>) {
  const fetched = vi.fn((_url: string, _options: RequestInit) => Promise.resolve(answer()));
  vi.stubGlobal("fetch", fetched);
  return fetched;
}

function problem(status: number, body: object): () => Response {
  return () => new Response(JSON.stringify({ title: "Refused", status, ...body }), { status });
}

async function errorOf(promise: Promise<unknown>): Promise<ApiError> {
  const error = await promise.then(
    () => null,
    (reason: unknown) => reason,
  );
  expect(error).toBeInstanceOf(ApiError);
  return error as ApiError;
}

test("a write sends the session's token and a read does not", async () => {
  const fetched = answerWith(() => new Response("{}"));
  setCsrfToken("test-key");

  await request("/api/v1/x");
  await request("/api/v1/x", { method: "POST", headers: { "Content-Type": "application/json" } });

  const [read, write] = fetched.mock.calls.map(([, options]) => new Headers(options.headers));
  expect(read?.has("X-CSRF-Token")).toBe(false);
  expect(write?.get("X-CSRF-Token")).toBe("test-key");
  expect(write?.get("Content-Type")).toBe("application/json");
});

test("an answer without content is undefined", async () => {
  answerWith(() => new Response(null, { status: 204 }));

  expect(await request("/api/v1/x", { method: "DELETE" })).toBeUndefined();
});

test("a good answer that cannot be read is a failure with words to show", async () => {
  for (const text of ["<h1>Hello</h1>", ""]) {
    answerWith(() => new Response(text, { status: 200 }));

    expect((await errorOf(request("/api/v1/x"))).message).toBe(
      "Waystack gave an answer that this page can't read. Please try again.",
    );
  }
});

test("a refused field is found by its name, and its message can be shown", async () => {
  answerWith(
    problem(422, {
      type: "urn:waystack:problem:invalid-request",
      detail: "Some values were refused: see errors.",
      errors: [{ location: "body.email", message: "Enter a valid email address." }],
    }),
  );

  const error = await errorOf(request("/api/v1/x", { method: "POST" }));

  expect(error).toMatchObject({
    status: 422,
    kind: "invalid-request",
    message: "Enter a valid email address.",
    fields: { email: "Enter a valid email address." },
  });
});

test.each([
  [problem(404, { type: "about:blank", detail: "No such roadmap." }), "No such roadmap."],
  [problem(404, { type: "about:blank" }), "Refused."],
  [
    () => new Response("<h1>Bad gateway</h1>", { status: 502 }),
    "Something went wrong in Waystack. Please try again.",
  ],
  [
    () => Promise.reject(new TypeError("Failed to fetch")),
    "Waystack does not answer. Check your connection and try again.",
  ],
])("every failure has words to show (%#)", async (answer, words) => {
  answerWith(answer);

  expect((await errorOf(request("/api/v1/x"))).message).toBe(words);
});

test("a request nobody waits for any more is not a failure of the app", async () => {
  const left = new AbortController();
  left.abort();
  answerWith(() => Promise.reject(new DOMException("left", "AbortError")));

  await expect(request("/api/v1/x", { signal: left.signal })).rejects.toThrow("left");
});
