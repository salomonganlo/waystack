import { type ComponentProps, useId } from "react";
import { useListKnownDomains } from "./api/generated";
import { TextField } from "./ui";

/** A field for a domain. It takes any name, and offers the usual ones and the developer's own. */
export function DomainField(props: ComponentProps<typeof TextField>) {
  const known = useListKnownDomains();
  const list = useId();
  return (
    <>
      <TextField list={list} maxLength={40} autoComplete="off" {...props} />
      <datalist id={list}>
        {known.data?.map((domain) => (
          <option key={domain} value={domain} />
        ))}
      </datalist>
    </>
  );
}
