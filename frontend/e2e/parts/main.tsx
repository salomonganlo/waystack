/** Only for the browser tests: the website, and in it one page for each part that another page
 * will hold. Once the profile and the roadmap page show these parts, the tests open those pages
 * and this folder goes. */

import { QueryClientProvider } from "@tanstack/react-query";
import { createRoot } from "react-dom/client";
import { createBrowserRouter, useParams } from "react-router";
import { RouterProvider } from "react-router/dom";
import { useGetPath, useGetRoadmap } from "../../src/api/generated";
import { queryClient } from "../../src/api/queryClient";
import { ProfileSettings } from "../../src/pages/profile/ProfileSettings";
import { Market } from "../../src/pages/roadmap/Market";
import { routes } from "../../src/routes";
import { Card, Loaded, Page } from "../../src/ui";
import "../../src/styles.css";

function SettingsPage() {
  return (
    <Page title="Settings">
      {/* The profile page has a lot above them. */}
      <Card title="Above the settings">
        <div style={{ height: "150vh" }} />
      </Card>
      <ProfileSettings />
    </Page>
  );
}

function MarketPage() {
  const roadmapId = Number(useParams().roadmapId);
  const roadmap = useGetRoadmap(roadmapId);
  const path = useGetPath(roadmapId);
  return (
    <Page title="Market">
      <Card title="Learning path">
        <Loaded query={path}>
          {({ steps }) => (
            <ol>
              {steps.map((step) => (
                <li key={step.id}>{step.skill.label}</li>
              ))}
            </ol>
          )}
        </Loaded>
      </Card>
      <Loaded query={roadmap}>{(data) => <Market roadmap={data} />}</Loaded>
    </Page>
  );
}

const [website] = routes;
website?.children?.unshift(
  { path: "parts/settings", element: <SettingsPage /> },
  { path: "parts/market/:roadmapId", element: <MarketPage /> },
);
const router = createBrowserRouter(routes, { basename: "/app/" });

const element = document.getElementById("root");
if (element === null) throw new Error("index.html has no #root");
createRoot(element).render(
  <QueryClientProvider client={queryClient}>
    <RouterProvider router={router} />
  </QueryClientProvider>,
);
