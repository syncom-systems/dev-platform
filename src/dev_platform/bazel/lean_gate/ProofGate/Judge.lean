import ProofGate.Facts
import ProofGate.Record

/-! The verdict on a Lean suite, from what the reading programs wrote. Pure: it runs nothing of the suite.

  facts        the facts of every module of the suite were read, completely
  replay       the kernel accepted every declaration of every module when they were checked again
  declaration  no `sorry`, no axiom beyond the standard three, no opaque, unsafe, partial, implemented_by or extern
               constant
  register     at least one theorem is registered, and every registered name is a theorem of the suite
  vacuity      every registered theorem's variables and hypotheses can hold together (premise_witnesses.lean)
  determinacy  every relation declared `determinate` or `total_determinate` gives at most one outcome per input
  totality     every relation declared `total` or `total_determinate` gives an outcome for every input
  emptiness    every declared relation relates some input to some outcome
  outcome      every outcome of every declared decision is reached by some input (specification_obligations.lean)

That every module compiled is the build's to say: a module that does not compile leaves nothing to judge. The two
recorded files (`statement`, `definition`) are compared by the test (verify.bzl). -/

open Lean

namespace ProofGate

structure Problem where
  category : String
  text : String

instance : ToString Problem := ⟨fun p => s!"{p.category}: {p.text}"⟩

/-- What a suite is judged on. -/
structure Suite where
  modules : Array String
  theorems : Array String
  /-- Relation and declared kind. -/
  relations : Array (String × String) := #[]
  decisions : Array String := #[]
  facts : Run
  /-- By module. -/
  replays : Array (String × Run)
  premises : Run
  obligations : Option Run := none

structure Verdict where
  problems : Array Problem
  statements : Array String
  definitions : Array String

def Verdict.categories (verdict : Verdict) : Array String := distinct (verdict.problems.map (·.category))

def limits : List String := [
  "that a registered statement says what its author meant",
  "that a hypothesis inside a conclusion can hold: only the variables and hypotheses at the head of a registered statement are witnessed",
  "that a relation or decision the suite does not declare gives one outcome per input or reaches every outcome: only the declared ones are judged",
  "that a relation is declared the kind its author owes: one declared determinate is not asked for an outcome on every input, and one declared total is not asked for a single outcome",
  "where a relation declared determinate is silent: it is shown to relate one input to an outcome, and may be silent on every other",
  "that the inputs shown to reach an outcome lie at its threshold: one input per outcome is shown, wherever it lies",
  "that the recorded statements and definitions are the ratified ones: whoever may change the recorded files may change the claim",
  "that the release's Lean packages hold only checked declarations: they are not checked in the kernel again, and an axiom of theirs is seen only where a declaration of the suite depends on it",
  "anything about code that is not Lean, or about a compiled Lean program beyond the declarations checked here",
  "that the Lean kernel of the pinned toolchain is sound: both checks use it",
  "that the build ran isolated from the change it judges: a module's own initializers ran while it was compiled"]

def standardAxioms : List String := ["propext", "Classical.choice", "Quot.sound"]
def forbiddenMarkers : List String := ["axiom", "opaque", "quot", "unsafe", "partial", "implemented_by", "extern"]

def forbidden (decl : Decl) : Array String := distinct (decl.markers.filter forbiddenMarkers.contains)

/-- The markers that make a declaration something other than a checked one. The copy the compiler keeps of a recursive
definition is `partial` and `unsafe` by nature; the definition it is a copy of is the checked one. -/
def objectionable (facts : Facts) (decl : Decl) : Array String :=
  let suffix := "._unsafe_rec"
  let found := forbidden decl
  if !decl.name.endsWith suffix then found else
  match facts.find? (decl.name.dropEnd suffix.length).toString with
  | some checked => if (forbidden checked).isEmpty then found.filter (!["partial", "unsafe"].contains ·) else found
  | none => found

def list (xs : Array String) : String := ", ".intercalate xs.toList

def declarations (facts : Facts) : Array Problem := Id.run do
  let mut problems := #[]
  for decl in facts.decls do
    let markers := objectionable facts decl
    if !markers.isEmpty then problems := problems.push ⟨"declaration", s!"{decl.name} is {list markers}"⟩
    let foreign := distinct (decl.axioms.filter (!standardAxioms.contains ·))
    if !foreign.isEmpty then
      problems := problems.push ⟨"declaration", s!"{decl.name} depends on non-standard axioms: {list foreign}"⟩
  return problems

def field (object : Json) (key : String) : String := (object.getObjValAs? String key).toOption.getD "(not read)"

def premiseProblem (name : String) (entry : Json) : Option String :=
  match field entry "witness" with
  | "closed" | "inhabited" | "accepted" => none
  | "unknown" => none  -- no theorem: a register problem only
  | "missing" => s!"nothing shows the premises of {name} can hold: prove `theorem {name}.witness : {field entry "expected"}`"
  | "different" =>
    s!"{name}.witness states `{field entry "found"}`; the premises of {name} are `{field entry "expected"}`"
  | other => s!"the premises of {name} were read as {other}"

def vacuity (run : Run) (theorems : Array String) : Array Problem := Id.run do
  let mut problems := #[]
  if !run.succeeded then problems := problems.push s!"the premises run ended with status {run.ended}"
  let objects := run.objects
  let counted := (objects.filter (·.1 == "witnessed")).getLast?.bind fun (_, o) => (o.getObjValAs? Nat "theorems").toOption
  if counted != some theorems.size then
    let finished := (counted.map toString).getD "no"
    problems := problems.push s!"the premises run finished {finished} theorems of {theorems.size} registered"
  for name in distinct theorems do
    match (objects.filter fun (k, o) => k == "premises" && field o "name" == name).getLast? with
    | none => problems := problems.push s!"the premises of {name} were not read"
    | some (_, entry) => if let some text := premiseProblem name entry then problems := problems.push text
  return problems.map (⟨"vacuity", ·⟩)

def owedCategories : String → Option (List String)
  | "determinate" => some ["determinacy", "emptiness"]
  | "total" => some ["totality", "emptiness"]
  | "total_determinate" => some ["determinacy", "totality", "emptiness"]
  | "decision" => some ["outcome"]
  | _ => none

def owes : String → String
  | "determinacy" => "gives at most one outcome per input"
  | "totality" => "gives an outcome for every input"
  | "emptiness" => "relates any input to an outcome"
  | _ => "reaches this outcome"

def called (kind : String) : String :=
  if kind == "decision" then kind else s!"{" ".intercalate (kind.splitOn "_")} relation"

def owedProblem (category kind name : String) (entry : Json) : Option String :=
  match field entry "verdict" with
  | "accepted" => none
  | "missing" =>
    s!"nothing shows {called kind} {name} {owes category}: prove `theorem {field entry "theorem"} : {field entry "expected"}`"
  | "different" =>
    s!"{field entry "theorem"} states `{field entry "found"}`; {called kind} {name} owes `{field entry "expected"}`"
  | other => s!"what {called kind} {name} owes was read as {other}"

def owedBy (kind name : String) (categories : List String) (owed : List Json) : Array Problem := Id.run do
  let mut problems := #[]
  let entries := owed.filter fun e => field e "of" == kind && field e "name" == name
  let unreadable := entries.find? fun e => ["unknown", "unsupported"].contains (field e "verdict")
  for category in categories do
    if let some entry := unreadable then
      let text := if field entry "verdict" == "unknown" then s!"declared {called kind} {name} is not in the suite"
        else s!"{name} cannot be read as a {called kind}: {field entry "reason"}"
      problems := problems.push ⟨category, text⟩
      continue
    let ofCategory := entries.filter (field · "owes" == category)
    if ofCategory.isEmpty then
      problems := problems.push ⟨category, s!"what {called kind} {name} owes for its {category} was not read"⟩
    for entry in ofCategory do
      if let some text := owedProblem category kind name entry then problems := problems.push ⟨category, text⟩
  return problems

def obligations (run : Option Run) (relations : Array (String × String)) (decisions : Array String) : Array Problem := Id.run do
  if relations.isEmpty && decisions.isEmpty then return #[]
  let declared := (relations.map fun (name, kind) => (kind, name)) ++ (distinct decisions).map (("decision", ·))
  let declared := declared.qsort fun a b => a.1 < b.1 || (a.1 == b.1 && a.2 < b.2)
  let mut problems : Array Problem := #[]
  for (kind, name) in declared do
    if (owedCategories kind).isNone then
      problems := problems.push ⟨"determinacy", s!"relation {name} is declared {kind}, which is no kind of relation"⟩
  if !problems.isEmpty then return problems
  let every := distinct (declared.flatMap fun (kind, _) => ((owedCategories kind).getD []).toArray)
  let some run := run | return every.map (⟨·, "what the declared relations and decisions owe was not read"⟩)
  if !run.succeeded then
    problems := problems ++ every.map (⟨·, s!"the obligations run ended with status {run.ended}"⟩)
  let objects := run.objects
  let counted := (objects.filter (·.1 == "obliged")).getLast?.bind fun (_, o) => do
    return (← (o.getObjValAs? Nat "relations").toOption, ← (o.getObjValAs? Nat "decisions").toOption)
  if counted != some (relations.size, decisions.size) then
    let finished := match counted with
      | some (r, d) => s!"{r} relations and {d} decisions"
      | none => "nothing"
    problems := problems ++ every.map
      (⟨·, s!"the obligations run finished {finished} of {relations.size} relations and {decisions.size} decisions declared"⟩)
  let owed := (objects.filter (·.1 == "obligation")).map (·.2)
  for (kind, name) in declared do
    problems := problems ++ owedBy kind name ((owedCategories kind).getD []) owed
  return problems

def judge (suite : Suite) : Verdict := Id.run do
  let mut problems : Array Problem := #[]
  if !suite.facts.succeeded then
    problems := problems.push ⟨"facts", s!"the facts run ended with status {suite.facts.ended}"⟩
  let (facts, incomplete) := readFacts suite.facts
  problems := problems ++ incomplete.map (⟨"facts", ·⟩)
  let expected := distinct suite.modules
  if expected.isEmpty then problems := problems.push ⟨"facts", "the suite has no module"⟩
  if facts.modules != expected then
    problems := problems.push ⟨"facts", s!"the suite's modules are {list expected} and the facts hold {list facts.modules}"⟩
  for module in expected do
    unless suite.replays.any fun (name, run) => name == module && replayed module run do
      problems := problems.push
        ⟨"replay", s!"module {module} was not accepted by the kernel when its declarations were checked again"⟩
  problems := problems ++ declarations facts
  if suite.theorems.isEmpty then
    problems := problems.push ⟨"register", "no theorem is registered: a gate over nothing accepts everything"⟩
  let (statements, unregistered) := statementLines facts suite.theorems
  problems := problems ++ unregistered.map (⟨"register", ·⟩)
  problems := problems ++ vacuity suite.premises suite.theorems
  problems := problems ++ obligations suite.obligations suite.relations suite.decisions
  return { problems, statements, definitions := definitionLines facts }

end ProofGate
