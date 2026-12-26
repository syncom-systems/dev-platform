import Lean.Data.Json

/-! What the reading programs print about a suite (environment_facts.lean, kernel_replay.lean), read back.
A line that does not say what it must is a problem, never a default. -/

open Lean

namespace ProofGate

structure Constructor where
  name : String
  written : String
  type : String

structure Decl where
  name : String
  kind : String
  markers : Array String
  axioms : Array String
  internals : Array String
  auxiliary : Bool
  matcher : Bool
  generatedLemma : Bool
  /-- The written declaration it was generated for; itself when somebody wrote it. -/
  root : Option String
  /-- Of a theorem's statement or a definition's value; empty for the other kinds. -/
  shape : String := ""
  statement : String := ""
  explicit : String := ""
  type : String := ""
  erased : String := ""
  proof : Bool := false
  constructors : Array Constructor := #[]

/-- One program's run: what it wrote and the status it ended with. -/
structure Run where
  log : String
  status : String

namespace Run

def lines (run : Run) : List String := (run.log.splitOn "\n").filter (· ≠ "")

def ended (run : Run) : String :=
  match run.status.trimAscii.toString with
  | "" => "(none)"
  | status => status

def succeeded (run : Run) : Bool := run.ended == "0"

/-- The JSON objects among the lines, each with its kind (`k`); other lines are passed over. -/
def objects (run : Run) : List (String × Json) :=
  run.lines.filterMap fun line =>
    match Json.parse line with
    | .ok object => (object.getObjValAs? String "k").toOption.map (·, object)
    | .error _ => none

end Run

def readConstructor (object : Json) : Except String Constructor := do
  return {
    name := ← object.getObjValAs? String "name"
    written := ← object.getObjValAs? String "written"
    type := ← object.getObjValAs? String "type" }

def readDecl (object : Json) : Except String Decl := do
  let kind ← object.getObjValAs? String "kind"
  let auxiliary ← object.getObjValAs? Bool "auxiliary"
  let decl : Decl := {
    name := ← object.getObjValAs? String "name"
    kind, auxiliary
    markers := ← object.getObjValAs? (Array String) "markers"
    axioms := ← object.getObjValAs? (Array String) "axioms"
    internals := ← object.getObjValAs? (Array String) "internals"
    matcher := ← object.getObjValAs? Bool "matcher"
    generatedLemma := ← object.getObjValAs? Bool "lemma"
    root := ← object.getObjValAs? (Option String) "root" }
  match kind with
  | "theorem" =>
    let decl := { decl with shape := ← object.getObjValAs? String "shape" }
    if auxiliary then return decl
    return { decl with
      statement := ← object.getObjValAs? String "statement"
      explicit := ← object.getObjValAs? String "explicit" }
  | "definition" =>
    return { decl with
      shape := ← object.getObjValAs? String "shape"
      type := ← object.getObjValAs? String "type"
      erased := ← object.getObjValAs? String "erased"
      proof := ← object.getObjValAs? Bool "proof" }
  | "inductive" =>
    return { decl with constructors := ← (← object.getObjValAs? (Array Json) "constructors").mapM readConstructor }
  | _ => return decl

structure Facts where
  modules : Array String := #[]
  /-- By name, in the order of names. -/
  decls : Array Decl := #[]
  byName : Std.HashMap String Decl := {}

def Facts.find? (facts : Facts) (name : String) : Option Decl := facts.byName[name]?

def Facts.rootOf (facts : Facts) (decl : Decl) : Option Decl := decl.root.bind facts.find?

def sorted (xs : Array String) : Array String := xs.qsort (· < ·)

/-- Sorted, each once. -/
def distinct (xs : Array String) : Array String :=
  (sorted xs).foldl (fun out x => if out.back? == some x then out else out.push x) #[]

inductive Fact where
  | module (name : String)
  | decl (decl : Decl)
  | count (modules decls : Nat)

def readFact (line : String) : Except String Fact := do
  let object ← Json.parse line
  match ← object.getObjValAs? String "k" with
  | "module" => return .module (← object.getObjValAs? String "name")
  | "decl" => return .decl (← readDecl object)
  | "facts" => return .count (← object.getObjValAs? Nat "modules") (← object.getObjValAs? Nat "decls")
  | other => throw s!"unknown fact {other}"

/-- The facts of a run, and why they are not complete. -/
def readFacts (run : Run) : Facts × Array String := Id.run do
  let mut problems : Array String := #[]
  let mut modules : Array String := #[]
  let mut byName : Std.HashMap String Decl := {}
  let mut counted : Option (Nat × Nat) := none
  let mut number := 0
  for line in run.lines do
    number := number + 1
    match readFact line with
    | .ok (.module name) => modules := modules.push name
    | .ok (.decl decl) => byName := byName.insert decl.name decl
    | .ok (.count inModules inDecls) => counted := some (inModules, inDecls)
    | .error reason => problems := problems.push s!"facts line {number} is not a fact ({reason}): {line.take 120}"
  modules := distinct modules
  match counted with
  | none => problems := problems.push "the facts do not end with their count: the run did not finish"
  | some (inModules, inDecls) =>
    if inModules != modules.size || inDecls != byName.size then
      problems := problems.push
        s!"the facts count {inModules} modules and {inDecls} declarations, and {modules.size} and {byName.size} were read"
  let decls := (byName.toArray.map (·.2)).qsort fun a b => a.name < b.name
  return ({ modules, decls, byName }, problems)

/-- Whether the replay of `module` ran to its last line: the kernel accepted every declaration of it. -/
def replayed (module : String) (run : Run) : Bool :=
  run.succeeded && match run.lines.getLast? with
    | none => false
    | some line => match Json.parse line with
      | .ok object => (object.getObjValAs? String "k").toOption == some "replayed" &&
          (object.getObjValAs? String "module").toOption == some module
      | .error _ => false

end ProofGate
