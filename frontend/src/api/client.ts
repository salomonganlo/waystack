/** What every generated API function calls: `fetch` with the session's CSRF token, and one kind of
 * error. Pages use the generated hooks (`./generated`), never this. */

import type { Problem } from "./generated/model";

const NO_TOKEN_NEEDED = new Set(["GET", "HEAD", "OPTIONS"]);

let csrfToken = "";

/** Called with each answer about the session (`session.ts`). */
export function setCsrfToken(token: string): void {
  csrfToken = token;
}

/** A refused or failed request. `message` can be shown as it is. */
export class ApiError extends Error {
  /** The HTTP status; 0 when there was no answer. */
  readonly status: number;
  /** The end of the problem's `type`, such as `not-signed-in`; empty when the status says it all. */
  readonly kind: string;
  /** The message of each refused field, by its name in the request's body. */
  readonly fields: Readonly<Record<string, string>>;

  constructor(status: number, problem?: Problem) {
    const refused = problem?.errors ?? [];
    const kind = /^urn:waystack:problem:(.+)$/.exec(problem?.type ?? "")?.[1] ?? "";
    super(wordsFor(status, kind, problem));
    this.name = "ApiError";
    this.status = status;
    this.kind = kind;
    this.fields = Object.fromEntries(
      refused.map(({ location, message }) => [location.replace(/^body\./, ""), message]),
    );
  }
}

/** The type of `error` in the generated hooks: Orval reads this name. */
export type ErrorType<_Problem> = ApiError;

function wordsFor(status: number, kind: string, problem?: Problem): string {
  if (status === 0) return "Waystack does not answer. Check your connection and try again.";
  if (status < 300) return "Waystack gave an answer that this page can't read. Please try again.";
  if (kind === "invalid-csrf-token") return "This page was out of date. Please try again.";
  if (problem?.errors?.length) return problem.errors.map(({ message }) => message).join(" ");
  if (problem?.detail) return problem.detail;
  if (status >= 500) return "Something went wrong in Waystack. Please try again.";
  return problem?.title ? `${problem.title}.` : "Waystack could not do that. Please try again.";
}

export async function request<T>(url: string, options: RequestInit = {}): Promise<T> {
  const headers = new Headers(options.headers);
  headers.set("Accept", "application/json");
  if (!NO_TOKEN_NEEDED.has(options.method ?? "GET")) headers.set("X-CSRF-Token", csrfToken);

  let response: Response;
  let text: string;
  try {
    response = await fetch(url, { ...options, headers, cache: "no-store" });
    text = await response.text();
  } catch (error) {
    if (options.signal?.aborted) throw error; // nobody waits for it any more
    throw new ApiError(0);
  }
  if (response.status === 204) return undefined as T;
  const body = parsed(text);
  if (!response.ok) throw new ApiError(response.status, body as Problem | undefined);
  if (body === undefined) throw new ApiError(response.status);
  return body as T;
}

/** The JSON in `text`; undefined when it is none, as in a proxy's own answer. */
function parsed(text: string): unknown {
  try {
    return JSON.parse(text);
  } catch {
    return undefined;
  }
}
