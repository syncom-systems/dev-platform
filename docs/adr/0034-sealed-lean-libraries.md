# 0034 Sealed Lean libraries

Status: Proposed. Extends the Lean rules of [ADR 0029](0029-sole-development-environment-authority.md) (platform-owned
verification toolchains).

## Context
Lean's module system separates what a module states from how it proves it: proofs, private declarations and unexposed
bodies are compiled into files of their own. `dp_lean_library` gave an importer all of those files. So:
- `import all` worked everywhere. Only a project's own audit could refuse it, after the fact.
- A change to one proof re-checked every module above it.

Projects with large suites wrote their own rules to avoid both, and could not move to the platform's.

## Decision
1. **The library that owns the modules seals them** (`sealed`). Its importers then get the exported view, whatever they
   declare. If the importer chose, forgetting to choose would open the library.
2. **Private access is a grant in the build file.** `import_all` names the module and the sealed modules it may read in
   full. A grant for a module that is not sealed is refused, and so is one for a module of the same library that is not
   imported.
3. **Enforced by what the action is given.** The private parts are not among its inputs. Lean 4.35 also gets a setup file
   that lists the one file to read for each sealed module, because it otherwise asks for every part.
4. **Files outside the module system are the exception, and say so** (`unsealed_deps`). Lean always reads every part of
   what they import. A library with modules in the module system cannot use it.
5. **Checks read everything.** Reports, the replay and the proof gate get all parts, as before.
6. **A sealed library may carry a check of its importers** (`dp_lean_consumer_check`). It follows the dependencies, so an
   importer neither names it nor can omit it, and its stamp is an input of whatever reads the checked modules. The project
   writes the check, because only it knows what its importers may use. Its negative controls state exactly what must be
   rejected.
7. **Opt-in.** Existing libraries, and the release's Lean packages, are read as before. A package's tactics run in the
   importer and need its compiled code.

## Limitations
- The public eliminators Lean generates for an inductive type are part of the exported view. An importer can depend on a
  representation through them. A project that must exclude that writes a consumer check.
- Consumer checks do not run over a library that uses `unsealed_deps`. The declaration is what a review sees.
- The exported view names the axioms each theorem rests on, so a proof that uses other axioms re-checks the importers.
- A sealed library's own tactics and macros cannot be run by its importers.
