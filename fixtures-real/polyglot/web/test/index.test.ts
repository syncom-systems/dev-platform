import { expect, test } from "vitest";

// the compiled package: TypeScript ran in the build, the test reads its output
import { line, supported } from "../dist/index.js";

test("a locked dependency resolves", () => {
  expect(supported(">=20", "22.1.0")).toBe(true);
  expect(supported(">=20", "18.0.0")).toBe(false);
});

test("the test runs on the Node.js line its target names", () => {
  // the platform names the line in the test's environment; the default target also states its own
  expect(line()).toBe(Number(process.env.DEV_PLATFORM_NODE_LINE));
  expect(process.env.EXPECTED_NODE_LINE ?? process.env.DEV_PLATFORM_NODE_LINE).toBe(process.env.DEV_PLATFORM_NODE_LINE);
});
