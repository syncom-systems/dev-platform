// A committed CommonJS loader, as napi-rs generates one: it requires the addon by platform name.
const platform = { "darwin-arm64": "darwin-arm64", "linux-x64": "linux-x64-gnu", "linux-arm64": "linux-arm64-gnu" }[
  `${process.platform}-${process.arch}`
];

module.exports = require(`./polyglot-native.${platform}.node`);
