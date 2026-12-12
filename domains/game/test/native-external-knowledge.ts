import { execFileSync } from "node:child_process";
import { join } from "node:path";
import { fileURLToPath } from "node:url";

export type ExternalKnowledgeQuery = {
  type: "sources" | "teardowns" | "skills";
  q?: string;
  category?: string;
  authority?: string;
  status?: string;
  limit?: number;
};

const gameRoot = fileURLToPath(new URL("../", import.meta.url));
const metadata = JSON.parse(execFileSync("cargo", [
  "metadata", "--locked", "--no-deps", "--format-version", "1",
  "--manifest-path", "native-knowledge/Cargo.toml",
], { cwd: gameRoot, encoding: "utf8" }));
const binary = join(metadata.target_directory, "debug",
  "ordivon-game-external-knowledge" + (process.platform === "win32" ? ".exe" : ""));

// Independent test consumer of the native process, not a production adapter.
export function queryExternalKnowledge(query: ExternalKnowledgeQuery): any {
  const args = Object.entries(query)
    .filter(([, value]) => value !== undefined)
    .flatMap(([key, value]) => ["--" + key, String(value)]);
  return JSON.parse(execFileSync(binary, args, { cwd: gameRoot, encoding: "utf8" }));
}
