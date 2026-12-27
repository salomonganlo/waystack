import type { RouteObject } from "react-router";
import { NewGoalPage } from "./NewGoalPage";
import { ProfilePage } from "./ProfilePage";
import { SkillMapPage } from "./SkillMapPage";

/** The skill profile, the GitHub import, the skill map and choosing a goal. */
export const profileRoutes: RouteObject[] = [
  { path: "profile", element: <ProfilePage /> },
  { path: "skill-map", element: <SkillMapPage /> },
  { path: "roadmaps/new", element: <NewGoalPage /> },
];
