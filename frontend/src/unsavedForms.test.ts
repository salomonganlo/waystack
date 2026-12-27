import { expect, test, vi } from "vitest";
import { unsavedForms } from "./unsavedForms";

test("with two forms on a page, saving one still asks about the other", () => {
  const onNone = vi.fn();
  const forms = unsavedForms(onNone);
  forms.add("evidence");
  forms.add("description");

  forms.forget("evidence");
  expect(forms.has("evidence")).toBe(false);
  expect(forms.isAny()).toBe(true);
  expect(onNone).not.toHaveBeenCalled();

  forms.forget("description");
  expect(forms.isAny()).toBe(false);
  expect(onNone).toHaveBeenCalledOnce();
});

test("a form that had nothing unsaved changes nothing for the others", () => {
  const onNone = vi.fn();
  const forms = unsavedForms(onNone);
  forms.add("evidence");

  forms.forget("description");

  expect(forms.isAny()).toBe(true);
  expect(onNone).not.toHaveBeenCalled();
});
