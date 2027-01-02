// Loads the Rust addon the way a napi-rs loader does: by platform name, in the package's native/.
const assert = require("node:assert");
const path = require("node:path");

const platform = { "darwin-arm64": "darwin-arm64", "linux-x64": "linux-x64-gnu", "linux-arm64": "linux-arm64-gnu" }[
  `${process.platform}-${process.arch}`
];
const addon = require(path.join(__dirname, "native", `polyglot-native.${platform}.node`));

assert.strictEqual(
  addon.sha256Hex("abc"),
  "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad",
);
assert.strictEqual(Number(process.versions.node.split(".")[0]), Number(process.env.DEV_PLATFORM_NODE_LINE));
console.log(`addon loaded on Node.js ${process.versions.node}`);
