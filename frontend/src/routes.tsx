import type { RouteObject } from "react-router";
import { App } from "./App";
import { accountRoutes } from "./pages/account/routes";
import { Crashed } from "./pages/Crashed";
import { Home } from "./pages/Home";
import { NotFound } from "./pages/NotFound";
import { profileRoutes } from "./pages/profile/routes";
import { roadmapRoutes } from "./pages/roadmap/routes";

/** Every page, at its address. Each area lists its own in its folder, and `app/website.py` lists
 * them all: FastAPI answers 404 at any other. */
export const routes: RouteObject[] = [
  {
    element: <App />,
    errorElement: <Crashed />,
    children: [
      { index: true, element: <Home /> },
      ...profileRoutes,
      ...roadmapRoutes,
      ...accountRoutes,
      { path: "*", element: <NotFound /> },
    ],
  },
];
