import ProofGate.Judge

/-! Judges one suite. `lean --run judge.lean REQUEST PROBLEMS STATEMENTS DEFINITIONS`

REQUEST has one line per item: a key, then its values, separated by tabs.

  module M                          a module of the suite
  theorem T                         a registered theorem
  relation KIND NAME                a declared relation
  decision NAME                     a declared decision
  facts|premises|obligations LOG STATUS
  replay MODULE LOG STATUS

It writes the problems (one per line; the last line says how many), and the lines the two recorded files must hold. It
ends with status 0 whatever the verdict; the test reads it. -/

open ProofGate

def readRun (log status : String) : IO Run := return { log := ← IO.FS.readFile log, status := ← IO.FS.readFile status }

def text (lines : Array String) : String := lines.foldl (fun out line => out ++ line ++ "\n") ""

def main (args : List String) : IO UInt32 := do
  let [request, problemsPath, statementsPath, definitionsPath] := args
    | throw (IO.userError "usage: judge.lean REQUEST PROBLEMS STATEMENTS DEFINITIONS")
  let mut modules := #[]
  let mut theorems := #[]
  let mut relations := #[]
  let mut decisions := #[]
  let mut facts : Option Run := none
  let mut premises : Option Run := none
  let mut obligations : Option Run := none
  let mut replays := #[]
  for line in (← IO.FS.readFile request).splitOn "\n" do
    if line.isEmpty then continue
    match line.splitOn "\t" with
    | ["module", name] => modules := modules.push name
    | ["theorem", name] => theorems := theorems.push name
    | ["relation", kind, name] => relations := relations.push (name, kind)
    | ["decision", name] => decisions := decisions.push name
    | ["facts", log, status] => facts := some (← readRun log status)
    | ["premises", log, status] => premises := some (← readRun log status)
    | ["obligations", log, status] => obligations := some (← readRun log status)
    | ["replay", name, log, status] => replays := replays.push (name, ← readRun log status)
    | _ => throw (IO.userError s!"not a request: {line}")
  let some factsRun := facts | throw (IO.userError "the request names no facts")
  let some premisesRun := premises | throw (IO.userError "the request names no premises")
  let verdict := judge {
    modules, theorems, relations, decisions, replays, obligations, facts := factsRun, premises := premisesRun }
  let problems := verdict.problems.map fun p => " ".intercalate ((toString p).splitOn "\n")
  let limits := (limits.map ("does not establish: " ++ ·)).toArray
  IO.FS.writeFile problemsPath
    (text (problems ++ (if problems.isEmpty then limits else #[]) ++ #[s!"judged: {problems.size} problems"]))
  IO.FS.writeFile statementsPath (text verdict.statements)
  IO.FS.writeFile definitionsPath (text verdict.definitions)
  return 0
