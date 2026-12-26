import { QueryClientProvider } from "@tanstack/react-query";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { createBrowserRouter } from "react-router";
import { RouterProvider } from "react-router/dom";
import { queryClient } from "./api/queryClient";
import { routes } from "./routes";
import "./styles.css";

const router = createBrowserRouter(routes, { basename: import.meta.env.BASE_URL });

const element = document.getElementById("root");
if (element === null) throw new Error("index.html has no #root");
const root = createRoot(element);
root.render(
  <StrictMode>
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} />
    </QueryClientProvider>
  </StrictMode>,
);

// The browser may keep a page that is left (`persisted`), and Back then shows it as it was, with
// what it held of another developer. So it is emptied on the way out, and loaded again when it
// comes back (#207).
window.addEventListener("pagehide", ({ persisted }) => {
  if (persisted) root.unmount();
});
window.addEventListener("pageshow", ({ persisted }) => {
  if (persisted) window.location.reload();
});
