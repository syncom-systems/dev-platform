// dev-platform (ADR 0035): runs an executable an npm package declares (`bin` of its package.json) from the
// node_modules of the current directory, as `npx` would, without npm:
//
//     node run_bin.cjs <package> <bin> [arguments...]
//
// The package is found by walking up from the working directory, so a rule decides which directory's
// locked packages are used by where it runs.
const fs = require("fs");
const path = require("path");
const { pathToFileURL } = require("url");

function manifestOf(pkg) {
  for (let dir = process.cwd(); ; dir = path.dirname(dir)) {
    const candidate = path.join(dir, "node_modules", pkg, "package.json");
    if (fs.existsSync(candidate)) return candidate;
    if (path.dirname(dir) === dir) return null;
  }
}

async function main() {
  const [pkg, bin, ...args] = process.argv.slice(2);
  if (!pkg || !bin) {
    console.error("dev-platform run_bin: usage: run_bin.cjs <package> <bin> [arguments...]");
    process.exit(2);
  }
  const manifest = manifestOf(pkg);
  if (!manifest) {
    console.error(
      `dev-platform run_bin: ${pkg} is not in node_modules above ${process.cwd()}: ` +
        `add :node_modules/${pkg} to the rule's dependencies (and the package to package.json)`,
    );
    process.exit(2);
  }
  const declared = JSON.parse(fs.readFileSync(manifest, "utf8")).bin;
  const bins = typeof declared === "string" ? { [pkg.split("/").pop()]: declared } : declared || {};
  if (!bins[bin]) {
    console.error(
      `dev-platform run_bin: ${pkg} declares no executable ${bin} (it has: ${Object.keys(bins).join(", ") || "none"})`,
    );
    process.exit(2);
  }
  // the real path: the executable's own imports resolve from the package's place in the store
  const script = fs.realpathSync(path.join(path.dirname(manifest), bins[bin]));
  process.argv = [process.argv[0], script, ...args];
  await import(pathToFileURL(script).href);
}

main().catch((e) => {
  console.error(e);
  process.exit(1);
});
