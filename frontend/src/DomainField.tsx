import type { ComponentProps } from "react";
import { TextField } from "./ui";

/** A field for a domain, which takes any name. The one place for the usual ones to be offered. */
export function DomainField(props: ComponentProps<typeof TextField>) {
  return <TextField maxLength={40} autoComplete="off" {...props} />;
}
