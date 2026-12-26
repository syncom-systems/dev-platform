/-
Says, for each registered theorem, whether what it assumes can hold at all.

`lean --run premise_witnesses.lean MODULE... theorem:NAME...`

A theorem `∀ x₁ … xₙ, C` is true of nothing when no values of `x₁ … xₙ` exist: a hypothesis that
contradicts another, or a structure whose invariant nothing satisfies. Such a theorem compiles, passes the
kernel and keeps its recorded statement. This reads each registered theorem's variables and hypotheses and
prints one line per theorem, `{"k":"premises","name":…,"witness":…}`:

  closed     the statement has no variable and no hypothesis; nothing to witness
  inhabited  it has no hypothesis, and Lean finds an instance of `Nonempty` for each variable's type
  accepted   the suite holds a theorem `NAME.witness` that states `∃ x₁ … xₙ, True` over the same
             variables and hypotheses, in the same order
  missing    a witness is needed and `NAME.witness` is not in the environment; `expected` is its statement
  different  `NAME.witness` states something else; `expected` and `found` are the two statements
  unknown    NAME is not a theorem of the environment

The last line is `{"k":"witnessed","theorems":n}`. Whether `NAME.witness` is itself proved is not judged
here: it is a declaration of the suite and the proof gate judges it as one.

Only the variables and hypotheses at the head of the statement are read. A hypothesis inside the
conclusion (`C` is itself `P → Q` behind a definition, or a conjunction of implications) is not.
-/
import Lean

open Lean Meta

namespace PremiseWitnesses

def printed (e : Expr) : MetaM String := do
  let opts (o : Options) : Options :=
    let o := o.set `format.width (1000000 : Nat)
    let o := o.set `pp.fullNames true
    let o := o.set `pp.deepTerms true
    let o := o.set `pp.funBinderTypes true
    let o := o.set `pp.maxSteps (100000000 : Nat)
    o.set `pp.oneline false
  let f ← withOptions opts (ppExpr e)
  return (f.pretty 1000000).replace "\n" " "

def jointly (xs : Array Expr) : MetaM Expr := do
  let mut acc := mkConst ``True
  for x in xs.reverse do
    acc ← mkAppM ``Exists #[← mkLambdaFVars #[x] acc]
  return acc

def everyTypeHasAnInstance (xs : Array Expr) : MetaM Bool := do
  for x in xs do
    let type ← inferType x
    if ← isProp type then return false
    let found ← try
        let instance? ← synthInstance? (← mkAppM ``Nonempty #[type])
        pure instance?.isSome
      catch _ => pure false
    unless found do return false
  return true

def describe (name : Name) : MetaM Json := do
  let env ← getEnv
  let some (.thmInfo theorem_) := env.find? name
    | return Json.mkObj [("k", "premises"), ("name", toString name), ("witness", "unknown")]
  forallTelescope theorem_.type fun xs _ => do
    let fields : List (String × Json) := [("k", Json.str "premises"), ("name", Json.str (toString name)), ("binders", Json.num xs.size)]
    if xs.isEmpty then return Json.mkObj (fields ++ [("witness", Json.str "closed")])
    if ← everyTypeHasAnInstance xs then return Json.mkObj (fields ++ [("witness", Json.str "inhabited")])
    let expected ← instantiateMVars (← jointly xs)
    let fields := fields ++ [("expected", Json.str (← printed expected))]
    let some (.thmInfo witness) := env.find? (name ++ `witness)
      | return Json.mkObj (fields ++ [("witness", Json.str "missing")])
    let stated := witness.type.instantiateLevelParams witness.levelParams (theorem_.levelParams.map mkLevelParam)
    if witness.levelParams.length == theorem_.levelParams.length && (← withNewMCtxDepth (isDefEq stated expected)) then
      return Json.mkObj (fields ++ [("witness", Json.str "accepted")])
    return Json.mkObj (fields ++ [("witness", Json.str "different"), ("found", Json.str (← printed witness.type))])

end PremiseWitnesses

open PremiseWitnesses in
unsafe def main (args : List String) : IO UInt32 := do
  let marker := "theorem:"
  let modules := args.filter (!·.startsWith marker)
  let theorems := args.filter (·.startsWith marker) |>.map (·.drop marker.length)
  if modules.isEmpty then
    IO.eprintln "usage: premise_witnesses.lean MODULE... theorem:NAME..."
    return 2
  searchPathRef.set (← addSearchPathFromEnv {})
  enableInitializersExecution
  let env ← importModules (modules.toArray.map ({ module := ·.toName })) {} (trustLevel := 0) (loadExts := true)
  let ctx : Core.Context := { fileName := "<premise_witnesses>", fileMap := default, maxHeartbeats := 0 }
  for name in theorems do
    let (json, _) ← (describe name.toName).run'.toIO ctx { env }
    IO.println json.compress
  IO.println (Json.mkObj [("k", "witnessed"), ("theorems", theorems.length)]).compress
  return 0
