# 0033 Lean proof gate

Status: Proposed. Extends the Lean rules of [ADR 0029](0029-sole-development-environment-authority.md) (platform-owned
verification toolchains).

## Context
`dp_lean_library` shows that Lean accepted a project's files. That is less than it looks:
- Source can turn the kernel's check off, bring an axiom, or carry an elaborator that says anything.
- A theorem can be true because its premises never hold, or because a definition under it changed.
- `#print axioms` with a golden file covers only the theorems somebody remembered to list.

Projects answered this each in their own way, with their own copy of the checks and their own Lean pin. The most complete
of them, a gate with a corpus of defective suites, was built in one repository and could not be used from another. The
owner decided on 2026-12-26 that the platform owns it.

## Decision
1. **One gate, shipped with the verify profile.** `dp_lean_proof_gate` is a rule of `//dev_platform:verify.bzl`, and its
   programs come with the launcher's overlay. A project declares the suite and its claim, never the checks.
2. **It judges what was compiled, not the source.** Four Lean programs read the compiled modules: every declaration with
   its axioms and markers, a second kernel check of each module, the premises of the registered theorems, and what the
   declared relations and decisions owe.
3. **The judge is written in Lean** and runs on the release's default Lean, whichever Lean the suite uses. The verify
   profile has no Python, and a judge is no reason to add one. It is pure: it sees the readings and nothing of the suite.
   It has its own SHA-256, because Lean's core library has no cryptographic hash.
4. **A run that did not finish is a refusal.** Each reading ends with a count or a closing line, and the judge asks for
   it. A Lean ended by a signal (out of memory) fails the action instead, so it is neither a verdict nor cached.
5. **The claim is two recorded files**, compared by the test and changed only by `<name>_record` and a review.
6. **No switch weakens it.** There is no allowlist of axioms, no skipped module and no baseline. `rejects` exists for
   negative controls and demands the refusal.
7. **The defects are the specification.** Each check has at least one suite in `//leangate` that compiles, has that one
   defect and must be refused for exactly that reason. They run in the platform's evidence and qualification.

## Limitations
- Both checks use the kernel of the pinned Lean, so a fault in that kernel is not seen. An independent checker would.
- The axioms and markers of a release package (Mathlib, Aeneas) are not judged by themselves, only where a declaration of
  the suite depends on them, and the packages are not checked again.
- An elaborator is refused in the suite. A project that needs its own must keep it out of the judged libraries.
- Elaboration-time code can read host files by absolute path, as for every Lean action
  ([verification](../verification.md#what-a-lean-check-can-reach)).
