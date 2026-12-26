import { useEffect } from "react";
import { useRouteError } from "react-router";
import { Layout } from "../layout/Layout";
import { Button, Card, Page } from "../ui";

/** In place of a page that failed to render: a mistake in the website. */
export function Crashed() {
  const error = useRouteError();
  useEffect(() => console.error(error), [error]);
  return (
    <Layout>
      <Page title="Something went wrong">
        <Card title="Something went wrong">
          <p className="mb-4 text-slate-700">
            This page stopped working. What you saved before is safe.
          </p>
          <Button onClick={() => window.location.reload()}>Load the page again</Button>
        </Card>
      </Page>
    </Layout>
  );
}
