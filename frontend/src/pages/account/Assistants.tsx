import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useId, useState } from "react";
import { ApiError } from "../../api/client";
import {
  getListAssistantsQueryKey,
  useListAssistants,
  useRemoveAssistant,
} from "../../api/generated";
import type { AssistantOut } from "../../api/generated/model";
import { dayOf } from "../../dates";
import { useKeptFocus } from "../../focus";
import { OneRequest } from "../../oneRequest";
import { Button, Card, ErrorMessage, Loaded, muted } from "../../ui";
import { plainId } from "./clientId";

/** The AI assistants that can use the developer's data, each with "Remove access". */
export function Assistants() {
  const assistants = useListAssistants();
  const queries = useQueryClient();
  const [list, keepFocus] = useKeptFocus<HTMLDivElement>();
  // Here and not in its row, which goes with the assistant, also when it was connected again.
  const [chosen, setChosen] = useState<AssistantOut>();
  const remove = useRemoveAssistant({
    mutation: {
      onError: async (error) => {
        if (error.status === 0) return; // no answer: reading again would get none either
        await queries.invalidateQueries({ queryKey: getListAssistantsQueryKey() });
      },
    },
  });
  const isGone =
    assistants.data !== undefined && !assistants.data.some(({ id }) => id === chosen?.id);
  // Once its row is no longer drawn: the answer can come a moment earlier.
  useEffect(() => {
    if (chosen && isGone) keepFocus();
  }, [chosen, isGone, keepFocus]);
  const isBack = assistants.data?.some(({ client_id }) => client_id === chosen?.client_id);
  return (
    <Card title="Connected assistants" id="assistants">
      <ErrorMessage error={remove.isPending ? null : inWords(remove.error, chosen)} />
      {/* Always there, so that a screen reader says what appears in it. */}
      <p role="status" className="mb-4 text-sm wrap-anywhere text-slate-700 empty:sr-only">
        {chosen && remove.isPending && `Removing the access of ${chosen.name}…`}
        {chosen &&
          remove.isSuccess &&
          !isBack &&
          `The access of ${chosen.name} was removed: it is refused from its next call on.`}
      </p>
      <Loaded query={assistants}>
        {(rows) => (
          <div ref={list} tabIndex={-1} className="focus:outline-none">
            {rows.length === 0 ? (
              <p className={muted}>
                No assistant is connected. An assistant is an AI app of yours, such as Claude or
                ChatGPT, that you allow to use your Waystack data.
              </p>
            ) : (
              <>
                <p className="mb-2 max-w-2xl text-sm text-slate-700">
                  These AI apps can use your Waystack data, because you allowed it. After “Remove
                  access” an assistant is refused from its next call on; to use it again, connect it
                  again.
                </p>
                <OneRequest>
                  <ul className="divide-y divide-slate-100">
                    {rows.map((assistant) => (
                      <Assistant
                        key={assistant.id}
                        assistant={assistant}
                        busy={remove.isPending}
                        onRemove={() => {
                          setChosen(assistant);
                          remove.mutate({ assistantId: assistant.id });
                        }}
                      />
                    ))}
                  </ul>
                </OneRequest>
              </>
            )}
          </div>
        )}
      </Loaded>
    </Card>
  );
}

function inWords(error: Error | null, chosen?: AssistantOut): Error | null {
  if (!(error instanceof ApiError) || error.kind !== "assistant-connected-again") return error;
  return new Error(
    `${chosen?.name} was connected again since this page was read, so it still has access. ` +
      "To end that too, remove it again.",
  );
}

interface AssistantProps {
  assistant: AssistantOut;
  busy: boolean;
  onRemove: () => void;
}

function Assistant({ assistant, busy, onRemove }: AssistantProps) {
  const { name, client_id, first_used_at, last_used_at } = assistant;
  const fullId = useId(); // tells apart two assistants of one site
  return (
    <li className="py-3 text-sm">
      <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-2">
        <div className="min-w-0">
          <p className="font-medium wrap-anywhere text-slate-900">{name}</p>
          <p className={muted}>
            First used {dayOf(first_used_at)} ·{" "}
            <span className="whitespace-nowrap">last used {dayOf(last_used_at)}</span>
          </p>
        </div>
        <Button
          look="danger"
          aria-label={`Remove access of ${name}`}
          aria-describedby={fullId}
          busy={busy}
          onClick={onRemove}
        >
          Remove access
        </Button>
      </div>
      <details className="mt-1">
        <summary className="w-fit cursor-pointer text-slate-500">Full ID</summary>
        <code id={fullId} className="text-xs wrap-anywhere text-slate-700">
          {plainId(client_id)}
        </code>
      </details>
    </li>
  );
}
