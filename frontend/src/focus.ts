/** Where the keyboard goes when the page changes under it. */

import { type RefObject, useCallback, useEffect, useRef } from "react";
import { useLocation } from "react-router";

/** For a part whose buttons can disappear with what they act on: `keepFocus()` once the change is
 * made puts the keyboard on the part (its element gets `ref` and `tabIndex={-1}`) when the button
 * goes, however late that is. Else the keyboard would start again at the top of the page. Someone
 * who went elsewhere meanwhile stays there. */
export function useKeptFocus<T extends HTMLElement>(): [RefObject<T | null>, () => void] {
  const ref = useRef<T>(null);
  const lastUsed = useRef<Node>(null); // what the person last went to or clicked
  const stopWaiting = useRef(() => {});
  useEffect(() => {
    const note = ({ target }: Event) => {
      if (target instanceof Node) lastUsed.current = target;
    };
    document.addEventListener("focusin", note, true);
    document.addEventListener("click", note, true);
    return () => {
      document.removeEventListener("focusin", note, true);
      document.removeEventListener("click", note, true);
      stopWaiting.current();
    };
  }, []);
  const keepFocus = useCallback(() => {
    const button = lastUsed.current;
    const settle = () => {
      if (button?.isConnected && lastUsed.current === button) return; // it is still there
      changes.disconnect();
      if (lastUsed.current !== button) return; // the person went elsewhere
      const { activeElement } = document;
      if (activeElement === null || activeElement === document.body) ref.current?.focus();
    };
    const changes = new MutationObserver(settle);
    stopWaiting.current();
    stopWaiting.current = () => changes.disconnect();
    changes.observe(document, { childList: true, subtree: true });
    settle();
  }, []);
  return [ref, keepFocus];
}

/** Scrolls to an element and keeps it in place while the page grows around it, as parts of a page
 * load later than others. Until the person scrolls, clicks or presses a key, or the function that
 * it gives is called. */
export function keepInPlace(target: Element): () => void {
  let place = 0;
  let height = 0;
  const scroll = () => {
    target.scrollIntoView();
    place = window.scrollY;
    height = document.body.scrollHeight;
  };
  const scrolled = () => {
    // The browser also scrolls when the page grows: that is not the person.
    if (window.scrollY !== place && document.body.scrollHeight === height) stop();
  };
  const growing = new ResizeObserver(scroll);
  const stop = () => {
    growing.disconnect();
    document.removeEventListener("scroll", scrolled);
    document.removeEventListener("pointerdown", stop, true);
    document.removeEventListener("keydown", stop, true);
  };
  scroll();
  growing.observe(document.body);
  document.addEventListener("scroll", scrolled);
  document.addEventListener("pointerdown", stop, true);
  document.addEventListener("keydown", stop, true);
  return stop;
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
  const letGo = useRef(() => {});
  const { hash, key } = useLocation();
  useEffect(() => () => letGo.current(), []);
  // biome-ignore lint/correctness/useExhaustiveDependencies: a link to where we are has a new key
  useEffect(() => {
    if (followed.current !== key) letGo.current(); // another link
    if (ref.current === null || hash !== `#${id}` || !isReady || followed.current === key) return;
    followed.current = key;
    opened?.(ref.current);
    letGo.current = keepInPlace(ref.current);
  }, [hash, key, id, isReady]);
  return ref;
}
