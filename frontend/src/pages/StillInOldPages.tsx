import { useLocation } from "react-router";
import { buttonClass, Card, Page } from "../ui";

/** A page this website doesn't have yet: the way to the one that exists, at the same address
 * without /app. It knows the same developer. */
export function StillInOldPages({ title }: { title: string }) {
  const { pathname, search, hash } = useLocation();
  return (
    <Page title={title}>
      <Card title={title}>
        <p className="mb-4 text-slate-700">This page is not in the new website yet.</p>
        <a href={`${pathname}${search}${hash}`} className={`inline-block ${buttonClass()}`}>
          Open it in the current pages
        </a>
      </Card>
    </Page>
  );
}
