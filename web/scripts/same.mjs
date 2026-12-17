// Exits 1 when two files differ: CI's "is the generated client current?" check.
import { readFileSync, rmSync } from "node:fs";

const [committed, fresh] = process.argv.slice(2);
const same = readFileSync(committed, "utf8") === readFileSync(fresh, "utf8");
rmSync(fresh);
if (!same) {
  console.error(`${committed} is out of date: run \`npm run gen:api\` and commit it`);
  process.exit(1);
}
