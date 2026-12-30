import { defineConfig } from "astro/config";

// Static output only - docs/architecture.md §5.2: no server, no query
// backend, the client fetches pre-computed JSON at runtime.
export default defineConfig({
  output: "static",
});
