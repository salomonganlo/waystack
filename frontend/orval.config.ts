import { defineConfig } from "orval";

// `npm run generate`: types and TanStack Query hooks from the committed API description, which
// `scripts/export_openapi.py` writes. The result is not committed.
export default defineConfig({
  waystack: {
    input: "./openapi.json",
    output: {
      target: "./src/api/generated/waystack.ts",
      schemas: "./src/api/generated/model",
      mode: "tags-split",
      client: "react-query",
      httpClient: "fetch",
      clean: true,
      override: {
        mutator: { path: "./src/api/client.ts", name: "request" },
        fetch: { includeHttpResponseReturnType: false },
      },
    },
  },
});
