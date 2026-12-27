/** A `Form` whose typed text is not lost (`unsaved.tsx`), for fields that keep their own text: they
 * have a `defaultValue`, or begin empty. */

import { type ComponentProps, useCallback, useEffect, useRef, useState } from "react";
import { onceAnswered } from "./api/queryClient";
import { Form } from "./ui";
import { useUnsaved } from "./unsaved";

/** While a field in the element `around` holds something else than it began with, leaving the page
 * asks first. Call `saved` before going to another page once it is saved. */
export function useTypedText() {
  const around = useRef<HTMLDivElement>(null);
  const [typed, setTyped] = useState(false);
  const forget = useUnsaved(typed);
  const fields = useCallback(
    () => [...(around.current?.querySelectorAll<HTMLInputElement>("input") ?? [])],
    [],
  );
  const look = useCallback(
    () => setTyped(fields().some(({ value, defaultValue }) => value !== defaultValue)),
    [fields],
  );
  // What is stored can become what is typed without this form: another button stored it.
  useEffect(() => {
    if (typed) look();
  });
  const saved = useCallback(() => {
    setTyped(false);
    forget();
  }, [forget]);
  return { around, fields, look, saved };
}

interface TypedFormProps extends ComponentProps<typeof Form> {
  /** Its fields show what is stored. Else they are for something new, and begin again once saved. */
  showsStored?: boolean;
}

/** Text that is typed while a request is under way stays, and is still unsaved. The keyboard stays
 * where it is. */
export function TypedForm({ showsStored = false, onSubmit, busy, ...rest }: TypedFormProps) {
  const { around, fields, look, saved } = useTypedText();
  const stored = useRef<string[] | null>(null);

  const texts = () => fields().map(({ value }) => value);
  const beginAgain = useCallback(() => around.current?.querySelector("form")?.reset(), [around]);
  const submit = (values: Record<string, string>) => {
    const sent = texts();
    onceAnswered(
      () => onSubmit(values),
      () => {
        if (!isSame(sent, texts())) return;
        saved();
        if (showsStored) stored.current = sent;
        else beginAgain();
      },
    );
  };

  // What is stored shows in the fields once it is read again. Until then they keep what was sent.
  useEffect(() => {
    if (busy || stored.current === null) return;
    const untouched = isSame(
      stored.current,
      fields().map(({ value }) => value),
    );
    stored.current = null;
    if (!untouched) return;
    for (const field of fields()) {
      // React leaves the default of a number field alone while the keyboard is in it.
      if (field.type === "number") field.defaultValue = field.value;
    }
    beginAgain();
  }, [busy, fields, beginAgain]);

  return (
    <div ref={around} onInput={look}>
      <Form {...rest} busy={busy} onSubmit={submit} />
    </div>
  );
}

const isSame = (one: string[], other: string[]) =>
  one.every((text, index) => text === other[index]);
