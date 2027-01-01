import { satisfies } from "semver";

/** Whether the running Node.js is one of the lines the package supports. */
export function supported(range: string, version: string = process.versions.node): boolean {
  return satisfies(version, range);
}

/** The major line of a Node.js version. */
export function line(version: string = process.versions.node): number {
  return Number(version.split(".")[0]);
}
