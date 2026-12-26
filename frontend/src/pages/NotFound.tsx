import { Link } from "react-router";
import { Card, Page } from "../ui";

export function NotFound() {
  return (
    <Page title="Page not found">
      <Card title="Page not found">
        <p className="text-slate-700">
          There is nothing at this address.{" "}
          <Link to="/" className="font-medium text-indigo-700 underline">
            Go to your start page
          </Link>
          .
        </p>
      </Card>
    </Page>
  );
}
