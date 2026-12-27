import type { RouteObject } from "react-router";
import { App } from "./App";
import { accountRoutes } from "./pages/account/routes";
import { Crashed } from "./pages/Crashed";
import { Home } from "./pages/Home";
import { NotFound } from "./pages/NotFound";
import { profileRoutes } from "./pages/profile/routes";
import { roadmapRoutes } from "./pages/roadmap/routes";

/** Every page, at its address after /app. Each area lists its own in its folder. */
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
