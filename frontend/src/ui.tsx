/** The parts every page is made of. They look as the HTMX pages' (`app/templates/_ui.html`), which
 * hold the same class lists until this website replaces them. */

import type { UseQueryResult } from "@tanstack/react-query";
import {
  type ButtonHTMLAttributes,
  createContext,
  type InputHTMLAttributes,
  type ReactNode,
  type SelectHTMLAttributes,
  useContext,
  useId,
} from "react";
import { ApiError } from "./api/client";
import { OneRequest, useSend } from "./oneRequest";

export const muted = "text-sm text-slate-500";

/** A page's title in the browser tab, and its content. */
export function Page({ title, children }: { title?: string; children: ReactNode }) {
  return (
    <>
      <title>{title ? `${title} · Waystack` : "Waystack"}</title>
      {children}
    </>
  );
}

export function Card({
  title,
  id,
  children,
}: {
  title: ReactNode;
  id?: string;
  children: ReactNode;
}) {
  const heading = useId();
  return (
    <section
      id={id}
      aria-labelledby={heading}
      className="rounded-xl border border-slate-200 bg-white p-6 shadow-sm"
    >
      <h2 id={heading} className="mb-4 text-lg font-semibold text-slate-900">
        {title}
      </h2>
      {children}
    </section>
  );
}

// --- Buttons and links that look like one ---------------------------------------------------

const BUTTONS = {
  primary:
    "rounded-md bg-indigo-600 px-4 py-2 text-sm font-semibold text-white shadow-xs hover:bg-indigo-500 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-indigo-600",
  secondary:
    "rounded-md border border-slate-300 bg-white px-3 py-1.5 text-sm font-medium text-slate-700 hover:bg-slate-50",
  danger:
    "rounded-md border border-red-200 bg-white px-3 py-1.5 text-sm font-medium text-red-700 hover:bg-red-50",
  small:
    "whitespace-nowrap rounded-md border border-slate-300 bg-white px-1.5 py-1 text-xs font-medium text-slate-700 hover:bg-slate-50",
};

export type ButtonLook = keyof typeof BUTTONS;

export function buttonClass(look: ButtonLook = "primary"): string {
  return `${BUTTONS[look]} aria-disabled:cursor-progress aria-disabled:opacity-60`;
}

interface ButtonProps extends ButtonHTMLAttributes<HTMLButtonElement> {
  look?: ButtonLook;
  /** Its request is under way: a second click does nothing. In a `Form` it knows by itself. */
  busy?: boolean;
}

/** Two quick clicks send one request (`oneRequest.tsx`). `aria-disabled` and not `disabled`, which would take the keyboard's focus away. */
export function Button({ look, busy, type = "button", onClick, className, ...rest }: ButtonProps) {
  const form = useContext(FormContext);
  const waits = busy ?? (type === "submit" && form.busy);
  const send = useSend();
  return (
    <button
      type={type}
      aria-disabled={waits || undefined}
      onClick={(event) => {
        if (waits) event.preventDefault();
        else if (onClick) send(() => onClick(event));
      }}
      className={`${buttonClass(look)} ${className ?? ""}`}
      {...rest}
    />
  );
}

// --- Forms ----------------------------------------------------------------------------------

interface FormState {
  busy: boolean;
  fields: Readonly<Record<string, string>>;
  messageId: string;
}

const FormContext = createContext<FormState>({ busy: false, fields: {}, messageId: "" });

interface FormProps {
  /** Gets the text of every field, by name. What was typed stays when the request is refused. */
  onSubmit: (values: Record<string, string>) => void;
  /** The mutation's `error` and `isPending`. */
  error: Error | null;
  busy: boolean;
  className?: string;
  children: ReactNode;
}

/** A form that sends one request: it shows why it was refused, marks the refused fields, and
 * sends nothing while a request is under way. */
export function Form(props: FormProps) {
  return (
    <OneRequest>
      <FormContent {...props} />
    </OneRequest>
  );
}

function FormContent({ onSubmit, error, busy, className, children }: FormProps) {
  const send = useSend();
  const messageId = useId();
  const fields = error instanceof ApiError ? error.fields : {};
  return (
    <form
      onSubmit={(event) => {
        event.preventDefault();
        if (busy) return;
        const typed = [...new FormData(event.currentTarget)];
        const values = Object.fromEntries(typed.map(([name, value]) => [name, String(value)]));
        send(() => onSubmit(values));
      }}
    >
      <ErrorMessage id={messageId} error={busy ? null : error} />
      <FormContext value={{ busy, fields, messageId }}>
        <div className={className}>{children}</div>
      </FormContext>
    </form>
  );
}

export const labelClass = "flex flex-col gap-1 text-sm font-medium text-slate-700";
export const fieldClass =
  "rounded-md border border-slate-300 bg-white px-3 py-2 text-sm shadow-xs focus:border-indigo-500 focus:ring-2 focus:ring-indigo-200 focus:outline-none aria-invalid:border-red-500";

/** What marks a field of a `Form` as refused, and names the reason. The fields below have it. */
export function useRefusal(name: string) {
  const { fields, messageId } = useContext(FormContext);
  const refused = name in fields;
  return {
    "aria-invalid": refused || undefined,
    "aria-describedby": refused ? messageId : undefined,
  };
}

interface TextFieldProps extends InputHTMLAttributes<HTMLInputElement> {
  label: string;
  name: string;
}

export function TextField({ label, name, className, ...rest }: TextFieldProps) {
  return (
    <label className={labelClass}>
      {label}
      <input
        name={name}
        {...useRefusal(name)}
        className={`${fieldClass} ${className ?? ""}`}
        {...rest}
      />
    </label>
  );
}

interface SelectFieldProps extends SelectHTMLAttributes<HTMLSelectElement> {
  label: string;
  name: string;
  options: readonly string[];
}

export function SelectField({ label, name, options, ...rest }: SelectFieldProps) {
  return (
    <label className={labelClass}>
      {label}
      <select name={name} {...useRefusal(name)} className={fieldClass} {...rest}>
        {options.map((option) => (
          <option key={option}>{option}</option>
        ))}
      </select>
    </label>
  );
}

// --- Loading, and what went wrong -----------------------------------------------------------

export function ErrorMessage({ error, id }: { error: Error | null; id?: string }) {
  if (error === null) return null;
  return (
    <p
      id={id}
      role="alert"
      className="mb-4 rounded-md border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-800"
    >
      {error.message}
    </p>
  );
}

/** A spinner and a line of text, while something loads or a request is under way. */
export function Working({ children = "Loading…" }: { children?: ReactNode }) {
  return (
    <p role="status" className="inline-flex items-center gap-2 text-sm text-slate-500">
      <span
        aria-hidden="true"
        className="inline-block size-4 shrink-0 animate-spin rounded-full border-2 border-slate-300 border-t-indigo-600"
      />
      <span>{children}</span>
    </p>
  );
}

interface LoadedProps<T> {
  /** What a generated `use…` query hook gave. Call the hook on a line of its own: TypeScript can't
   * infer its type from inside this prop. */
  query: UseQueryResult<T, Error>;
  children: (data: T) => ReactNode;
}

/** What a query answered; until then that it loads, or why it failed and a way to try again. Data
 * that was shown stays when reading it again fails. */
export function Loaded<T>({ query, children }: LoadedProps<T>) {
  if (query.data !== undefined) return children(query.data);
  if (query.error === null) return <Working />;
  return (
    <>
      <ErrorMessage error={query.error} />
      <Button look="secondary" onClick={() => query.refetch()}>
        Try again
      </Button>
    </>
  );
}
