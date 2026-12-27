import type { RouteObject } from "react-router";
import { StillInOldPages } from "../StillInOldPages";

/** The skill profile, the GitHub import, the skill map and choosing a goal. */
export const profileRoutes: RouteObject[] = [
  { path: "profile", element: <StillInOldPages title="Skill profile" /> },
  { path: "skill-map", element: <StillInOldPages title="Skill map" /> },
  { path: "roadmaps/new", element: <StillInOldPages title="New goal" /> },
];
