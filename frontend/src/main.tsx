import { QueryClientProvider } from "@tanstack/react-query";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { createBrowserRouter } from "react-router";
import { RouterProvider } from "react-router/dom";
import { queryClient } from "./api/queryClient";
import { routes } from "./routes";
import "./styles.css";

const router = createBrowserRouter(routes, { basename: import.meta.env.BASE_URL });

// Back can bring this page as it was left, with what it held then: of another developer, or stopped
// on the way out. It is loaded again instead (#207).
window.addEventListener("pageshow", ({ persisted }) => {
  if (persisted) window.location.reload();
});

const root = document.getElementById("root");
if (root === null) throw new Error("index.html has no #root");
createRoot(root).render(
  <StrictMode>
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} />
    </QueryClientProvider>
  </StrictMode>,
);
