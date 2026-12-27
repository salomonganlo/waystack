/** Where the keyboard goes when the page changes under it. */

import { type RefObject, useCallback, useEffect, useRef } from "react";
import { useLocation } from "react-router";

/** For a part whose buttons can disappear with what they act on: `keepFocus()` after the change
 * puts the keyboard on the part (its element gets `ref` and `tabIndex={-1}`), if its button is
 * gone. Else the keyboard would start again at the top of the page. */
export function useKeptFocus<T extends HTMLElement>(): [RefObject<T | null>, () => void] {
  const ref = useRef<T>(null);
  const keepFocus = useCallback(() => {
    // After the change is drawn: until then the button is still there.
    requestAnimationFrame(() => {
      const { activeElement } = document;
      if (activeElement === null || activeElement === document.body) ref.current?.focus();
    });
  }, []);
  return [ref, keepFocus];
}

/** Scrolls to an element that shows only once its data is there, when the address names it: the
 * browser has looked for it by then. `opened` runs too, to unfold it. An element that grows when
 * its data comes says when it `isReady`. Once for each link: reading the data again moves nothing. */
export function useNamedInAddress<T extends HTMLElement>(
  id: string,
  opened?: (element: T) => void,
  isReady = true,
): RefObject<T | null> {
  const ref = useRef<T>(null);
  const followed = useRef<string>(undefined);
  const { hash, key } = useLocation();
  // biome-ignore lint/correctness/useExhaustiveDependencies: a link to where we are has a new key
  useEffect(() => {
    if (ref.current === null || hash !== `#${id}` || !isReady || followed.current === key) return;
    followed.current = key;
    opened?.(ref.current);
    ref.current.scrollIntoView();
  }, [hash, key, id, isReady]);
  return ref;
}
