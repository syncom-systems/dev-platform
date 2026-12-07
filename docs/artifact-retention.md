# Retention of upstream artifacts

The owner approved release-controlled retention of upstream artifacts in principle (2026-12-07). This page is the
policy and how it is implemented. It uses the existing release infrastructure only: no new service and no new
storage location.

## Why

Every artifact the platform fetches is pinned by its SHA-256, so a changed artifact is never used: the fetch fails.
A pin cannot make the artifact available again, though. Retention is for artifacts whose upstream gives no
promise of identical bytes, so that a release stays rebuildable after its upstream changes or disappears.

## Policy

1. **What must be retained.** Every pinned source whose URL is generated on request rather than published once:
   - commit archives from `codeload.github.com`;
   - `github.com/<owner>/<repo>/archive/…`.

   Today these are the nine Lean package sources: Mathlib and its dependencies, and Aeneas's Lean library.
   `dev-platform` refuses a profile that pins such a source without a retention record, and the unit tests
   check the whole manifest.
2. **What is not retained.** Files a publisher released once and keeps are fetched from the publisher only. These
   are release assets, `static.rust-lang.org` dist files, the BCR modules' release archives and Google's NDK
   archives. Retaining these is allowed by the mechanism but is not required, and needs its own decision.
3. **Licences.** A copy is made only of an archive whose licence allows redistributing it unmodified. The
   allowed licences are Apache-2.0, MIT, BSD-2-Clause, BSD-3-Clause and ISC.
   - The retention record names the licence and the licence file.
   - At release time, the licence file inside the archive itself must contain that licence's text. Otherwise the
     release fails.
   - The archive is copied whole and unmodified, so its licence and notice files travel with it.
   - Artifacts whose terms restrict redistribution, such as the Android NDK and Xcode, are never retained.
4. **Where.** In the release that names the artifact, as a release asset. Releases are immutable, so a copy can
   be neither replaced nor removed. Assets are named by content, `upstream-<sha256>.tar.gz`, so a source pinned
   by several hosts or tools has one copy.
5. **Provenance.** The release carries `dev-platform-<version>.retained.json`. For each artifact it records:
   - the asset and its SHA-256;
   - the upstream URL;
   - every place in the manifest that pins it;
   - the licence, the licence file and that file's SHA-256.

   The release workflow attests the record's build provenance, together with the archive and the build
   environment.
6. **Use.** Bazel is given the upstream URL first, then the release's copy, with the one pinned SHA-256. The copy
   is used only when upstream fails or has changed, and it must be exactly the pinned bytes.
7. **Lifetime.** A retention record names the release that carries the copy, for example
   `"release": "0.18.0"`. Later releases keep naming that release while the pin is unchanged, so they do not
   copy it again. A new or changed pin names the release that introduces it.

## Implementation

**Manifest.** A source that is retained carries this record:

```json
"retain": {"license": "Apache-2.0", "license_file": "LICENSE", "release": "0.18.0"}
```

`tools/admit_baseline.py` writes the record and checks the licence when it admits a pin.

**Policy checks.** `dev_platform.retention` holds the policy:
- the sources that must be retained;
- the allowed licences;
- the URLs that Bazel is given;
- the collection of the copies and the provenance record.

**Release workflow.** In `release.yml`, `dev-platform release retain --version <v> --out out` does three
things:
- fetches each artifact this release retains, by its pinned digest;
- checks its licence file;
- writes the assets and the record.

These are published with the release.

**`tools/release.py`.**
- `ready` does the same collection before the release is tagged. It also refuses a record that names a release
  which is neither the one being made nor a published release holding that asset with that digest.
- `publish` re-checks the published record and the assets against the manifest at the tagged revision.

## What this does not do

- It does not mirror anything outside the platform's releases.
- It does not make a release depend on its copies: upstream is still tried first.
- It does not cover artifacts a project pins itself, such as crates and Python distributions in its
  `dependencies.lock`. Those come from registries whose files are immutable once published.
