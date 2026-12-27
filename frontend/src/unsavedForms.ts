/** The forms of the open page with unsaved answers, by an ID of their own. */
export interface UnsavedForms {
  add: (form: string) => void;
  /** Its answers are saved, or it left the page. */
  forget: (form: string) => void;
  has: (form: string) => boolean;
  isAny: () => boolean;
}

/** `onNone` is called when the last of them is saved or gone. */
export function unsavedForms(onNone: () => void): UnsavedForms {
  const forms = new Set<string>();
  return {
    add: (form) => void forms.add(form),
    forget: (form) => {
      if (forms.delete(form) && forms.size === 0) onNone();
    },
    has: (form) => forms.has(form),
    isAny: () => forms.size > 0,
  };
}
