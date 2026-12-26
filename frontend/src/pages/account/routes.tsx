import type { RouteObject } from "react-router";
import { StillInOldPages } from "../StillInOldPages";

/** "Your account": also for someone who may open nothing else. */
export const accountRoutes: RouteObject[] = [
  { path: "account", element: <StillInOldPages title="Your account" /> },
];
