/-
Has the kernel check every declaration of one compiled module again.

`lean --run kernel_replay.lean Module`

A compiled module is what its compilation wrote, and a compilation can be told not to check
(`debug.skipKernelTC`), or handed a term by an elaborator of its own. This reads the declarations the
module's file holds, loads only what the module imports, and adds each declaration through the kernel.
The last line is `{"k":"replayed","module":…,"constants":n}`; a declaration the kernel refuses ends the
run with the kernel's error instead, and no such line.

Nothing the module holds is executed here. That is why one more refusal lives in this file and not with
the facts, whose run executes the initializers of the modules it loads:
  - a declaration whose type names `IO` or a part of Lean's elaborator: an initializer, an elaborator, a
    command. A module that brings its own can make its compilation, and the facts run, say anything.
    Macros and syntax are text to text and are allowed, and so is a constant that is a piece of syntax: Lean stores
    the tactic of an automatic parameter (`h : p := by decide`) as one.

A file of Lean's `module` system compiles to a public part and to the rest. What is replayed is the full
module (`.olean.private`: every body, every proof, the private declarations), against the full view of
what it imports. The public part is what an importer was given, so it is compared with the full module:
every constant in it must be there with the same type, and either whole or as its statement alone.
-/
import Lean
import Lean.Replay

open Lean

def allowedOfLean : List Name := [`Lean.Macro, `Lean.Syntax, `Lean.ParserDescr, `Lean.TrailingParserDescr, `Lean.Grind, `Lean.Omega]

/-- A constant that only a program acting on the compiler or the world mentions in its type. -/
def ofAProgram (c : Name) : Bool :=
  [`IO, `EIO, `BaseIO].contains c.getRoot || (c.getRoot == `Lean && !allowedOfLean.any (·.isPrefixOf c))

/-- What a public part may say about a constant of the full module: the same thing, or its type alone
(a definition whose body is not exposed and a theorem are exported as their statements). -/
def sameOrStatement (exported full : ConstantInfo) : Bool :=
  exported.type == full.type && exported.levelParams == full.levelParams &&
  match exported, full with
  | .axiomInfo v, .axiomInfo w => v.isUnsafe == w.isUnsafe
  -- a partial definition (the compiler's copy of a recursive one) is exported as unsafe by Lean 4.35 and not by
  -- 4.31; what an importer proves with it is replayed against the full view, where it is partial
  | .axiomInfo v, .defnInfo w => w.safety == .partial || v.isUnsafe == (w.safety == .unsafe)
  | .axiomInfo v, .thmInfo _ => !v.isUnsafe
  | .axiomInfo v, .opaqueInfo w => v.isUnsafe == w.isUnsafe
  | .defnInfo v, .defnInfo w => v.value == w.value && v.safety == w.safety && v.hints == w.hints && v.all == w.all
  | .thmInfo v, .thmInfo w => v.value == w.value && v.all == w.all
  | .opaqueInfo v, .opaqueInfo w => v.value == w.value && v.isUnsafe == w.isUnsafe && v.all == w.all
  | .inductInfo v, .inductInfo w => v.ctors == w.ctors && v.all == w.all && v.numParams == w.numParams &&
      v.numIndices == w.numIndices && v.isRec == w.isRec && v.isUnsafe == w.isUnsafe &&
      v.isReflexive == w.isReflexive && v.numNested == w.numNested
  | .ctorInfo v, .ctorInfo w => v.induct == w.induct && v.cidx == w.cidx && v.numParams == w.numParams &&
      v.numFields == w.numFields && v.isUnsafe == w.isUnsafe
  | .recInfo v, .recInfo w => v.rules == w.rules && v.all == w.all && v.numParams == w.numParams &&
      v.numIndices == w.numIndices && v.numMotives == w.numMotives && v.numMinors == w.numMinors &&
      v.k == w.k && v.isUnsafe == w.isUnsafe
  | _, _ => false

/-- The full module of a module-system file. Its three files are one saved region split in three: the
later parts point into the earlier ones, so they are read together. -/
unsafe def fullModule (olean : System.FilePath) : IO ModuleData := do
  let parts ← readModuleDataParts #[olean, olean.addExtension "server", olean.addExtension "private"]
  let some (data, _) := parts[2]? | throw (IO.userError s!"{olean}: the private part was not read")
  return data

set_option linter.deprecated false in -- `Environment.replay` has another name in Lean 4.35 and not in 4.31
unsafe def main (args : List String) : IO UInt32 := do
  let [moduleName] := args | throw (IO.userError "usage: kernel_replay.lean Module")
  let module := moduleName.toName
  searchPathRef.set (← addSearchPathFromEnv {})
  let olean ← findOLean module
  let (exported, _) ← readModuleData olean
  let data ← if exported.isModule then fullModule olean else pure exported
  let mut constants : Std.HashMap Name ConstantInfo := {}
  for name in data.constNames, info in data.constants do
    constants := constants.insert name info
  if exported.isModule then
    for name in exported.constNames, info in exported.constants do
      match constants[name]? with
      | some full =>
        if !sameOrStatement info full then
          throw (IO.userError s!"{name}: the public part of {module} does not say what the module holds")
      | none => throw (IO.userError s!"{name}: in the public part of {module} and not in the module")
  let imported ← importModules data.imports {} (trustLevel := 0)
  let _ ← imported.replay constants
  for name in data.constNames, info in data.constants do
    if let some used := info.type.getUsedConstants.find? ofAProgram then
      throw (IO.userError s!"{name} is a program of the compiler or the world (its type names {used}): not allowed in the suite")
  IO.println (Json.mkObj [("k", "replayed"), ("module", moduleName), ("constants", constants.size)]).compress
  return 0
