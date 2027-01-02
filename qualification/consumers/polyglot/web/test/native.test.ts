import { expect, test } from "vitest";

// through the package's own loader, in Vitest's workers
import binding from "../native/binding.js";

test("the package's loader finds its Rust addon", () => {
  expect(binding.sha256Hex("abc")).toBe("ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad");
});
