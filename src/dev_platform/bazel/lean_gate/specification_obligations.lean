/-
Says, for each relation and decision a suite declares, which theorems about it the suite owes and whether
it holds them.

`lean --run specification_obligations.lean MODULE... KIND:NAME...`

A specification can be proved against and still say nothing: a relation that allows two outcomes for one
input decides nothing, a relation that allows no outcome for any input is determinate and says nothing, a
relation that allows no outcome for some input is silent there, and a decision with an outcome no input
reaches has a threshold nothing crosses. None of this shows in the shape of a theorem, so the suite names
the constants, says of each relation which kind it is, and this states what is owed.

A relation is NAME : x₁ → … → xₙ → O → Prop; its last argument is its outcome. Three theorems are known:

  NAME.determinate        `∀ x₁ … xₙ (a b : O), NAME x₁ … xₙ a → NAME x₁ … xₙ b → a = b`   at most one outcome
  NAME.total              `∀ x₁ … xₙ, ∃ o, NAME x₁ … xₙ o`                                 at least one outcome
  NAME.related_somewhere  `∃ x₁ … xₙ o, NAME x₁ … xₙ o`                                    it is not empty

  determinate:NAME        a partial relation. Owed: `determinate`, `related_somewhere`.
  total:NAME              a relation that may allow several outcomes. Owed: `total`, `related_somewhere`.
  total_determinate:NAME  exactly one outcome per input. Owed: `determinate`, `total`, `related_somewhere`.

`related_somewhere` is owed by every kind: `determinate` holds of the empty relation, and `total` holds of
any relation over inputs nothing inhabits.

  decision:NAME   NAME : x₁ → … → xₙ → T. Owed, when T is an inductive type without indices, one theorem
                  for each constructor `c` of T: `NAME.reaches_c`,
                  `∃ x₁ … xₙ fields, NAME x₁ … xₙ = c fields`. Owed, when T is `Prop`:
                  `NAME.holds_somewhere`, `∃ x₁ … xₙ, NAME x₁ … xₙ`, and `NAME.fails_somewhere`,
                  `∃ x₁ … xₙ, ¬ NAME x₁ … xₙ`.

One line per owed theorem,
`{"k":"obligation","of":KIND,"name":…,"owes":…,"theorem":…,"verdict":…,"expected":…}`, where `owes` is
`determinacy`, `totality`, `emptiness` or `outcome`:

  accepted     the suite holds the theorem and it states what is owed
  missing      the theorem is not in the environment
  different    the theorem states something else; `found` is its statement

A name that owes nothing readable gets one line with `verdict` `unknown` (not in the environment) or
`unsupported` (`reason` says why). The last line is `{"k":"obliged","relations":n,"decisions":m}`.

Every argument is quantified, type and instance arguments included. A theorem that only says something
exists (`related_somewhere`, `reaches_c`, `holds_somewhere`, `fails_somewhere`) may be stated at any
universe: one inhabited instance shows it. Whether an owed theorem is proved is not judged here: it is a
declaration of the suite and the proof gate judges it as one.
-/
import Lean

open Lean Meta

namespace SpecificationObligations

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

def existsOver (xs : Array Expr) (body : Expr) : MetaM Expr := do
  let mut acc := body
  for x in xs.reverse do
    acc ← mkAppM ``Exists #[← mkLambdaFVars #[x] acc]
  return acc

structure Owed where
  theoremName : Name
  statement : Expr
  owes : String
  anyUniverse : Bool := false

def lastComponent : Name → String
  | .str _ s => s
  | other => toString other

def owedByRelation (kind : String) (name : Name) (info : ConstantInfo) (levels : List Level) : MetaM (Except String (Array Owed)) :=
  forallTelescopeReducing (info.type.instantiateLevelParams info.levelParams levels) fun xs body => do
    unless body.isProp do return .error "its type does not end in Prop"
    if xs.isEmpty then return .error "it takes no argument; the last argument of a relation is its outcome"
    let inputs := xs.pop
    let outcome := xs[xs.size - 1]!
    let related := mkAppN (mkConst name levels) inputs
    let holds := mkApp related outcome
    let mut owed : Array Owed := #[]
    if kind != "total" then
      let statement ← withLocalDeclD `other (← inferType outcome) fun other => do
        let conclusion ← mkArrow holds (← mkArrow (mkApp related other) (← mkEq outcome other))
        instantiateMVars (← mkForallFVars (inputs ++ #[outcome, other]) conclusion)
      owed := owed.push { theoremName := name ++ `determinate, statement, owes := "determinacy" }
    if kind != "determinate" then
      let statement ← instantiateMVars (← mkForallFVars inputs (← existsOver #[outcome] holds))
      owed := owed.push { theoremName := name ++ `total, statement, owes := "totality" }
    let somewhere ← instantiateMVars (← existsOver xs holds)
    return .ok (owed.push { theoremName := name ++ `related_somewhere, statement := somewhere, owes := "emptiness", anyUniverse := true })

def owedByDecision (name : Name) (info : ConstantInfo) (levels : List Level) : MetaM (Except String (Array Owed)) :=
  forallTelescopeReducing (info.type.instantiateLevelParams info.levelParams levels) fun xs body => do
    if xs.isEmpty then return .error "it takes no argument, so it decides nothing"
    let applied := mkAppN (mkConst name levels) xs
    let result ← whnf body
    if result.isProp then
      return .ok #[
        { theoremName := name ++ `holds_somewhere, statement := ← instantiateMVars (← existsOver xs applied), owes := "outcome", anyUniverse := true },
        { theoremName := name ++ `fails_somewhere, statement := ← instantiateMVars (← existsOver xs (mkNot applied)), owes := "outcome", anyUniverse := true }]
    let .const typeName typeLevels := result.getAppFn
      | return .error "its result is neither an inductive type nor Prop"
    let some (.inductInfo induct) := (← getEnv).find? typeName
      | return .error "its result is neither an inductive type nor Prop"
    if induct.numIndices != 0 then return .error "its result type has indices"
    let params := result.getAppArgs.extract 0 induct.numParams
    let mut owed := #[]
    for ctor in induct.ctors do
      let built := mkAppN (mkConst ctor typeLevels) params
      let statement ← forallTelescope (← inferType built) fun fields _ => do
        instantiateMVars (← existsOver (xs ++ fields) (← mkEq applied (mkAppN built fields)))
      owed := owed.push { theoremName := name ++ Name.mkSimple ("reaches_" ++ lastComponent ctor), statement, owes := "outcome", anyUniverse := true }
    return .ok owed

def owedBy (kind : String) : Name → ConstantInfo → List Level → MetaM (Except String (Array Owed)) :=
  if kind == "decision" then owedByDecision else owedByRelation kind

def statedAsOwed (kind : String) (name : Name) (info : ConstantInfo) (owed : Owed) (found : ConstantVal) : MetaM Bool := do
  if owed.anyUniverse then
    let anyLevels ← info.levelParams.mapM fun _ => mkFreshLevelMVar
    let .ok again ← owedBy kind name info anyLevels | return false
    let some same := again.find? (·.theoremName == owed.theoremName) | return false
    isDefEq found.type same.statement
  else
    if found.levelParams.length != info.levelParams.length then return false
    let stated := found.type.instantiateLevelParams found.levelParams (info.levelParams.map mkLevelParam)
    withNewMCtxDepth (isDefEq stated owed.statement)

def describe (kind : String) (name : Name) : MetaM (Array Json) := do
  let env ← getEnv
  let about : List (String × Json) := [("k", Json.str "obligation"), ("of", Json.str kind), ("name", Json.str (toString name))]
  let some info := env.find? name
    | return #[Json.mkObj (about ++ [("verdict", Json.str "unknown")])]
  match ← owedBy kind name info (info.levelParams.map mkLevelParam) with
  | .error reason => return #[Json.mkObj (about ++ [("verdict", Json.str "unsupported"), ("reason", Json.str reason)])]
  | .ok owed =>
    owed.mapM fun one => do
      let fields := about ++ [("owes", Json.str one.owes), ("theorem", Json.str (toString one.theoremName)), ("expected", Json.str (← printed one.statement))]
      let some (.thmInfo found) := env.find? one.theoremName
        | return Json.mkObj (fields ++ [("verdict", Json.str "missing")])
      if ← statedAsOwed kind name info one found.toConstantVal then
        return Json.mkObj (fields ++ [("verdict", Json.str "accepted")])
      return Json.mkObj (fields ++ [("verdict", Json.str "different"), ("found", Json.str (← printed found.type))])

end SpecificationObligations

open SpecificationObligations in
unsafe def main (args : List String) : IO UInt32 := do
  let relationKinds := ["determinate", "total", "total_determinate"]
  let declared := args.filter (·.contains ':') |>.map fun a => ((a.splitOn ":").head!, ":".intercalate (a.splitOn ":").tail!)
  let modules := args.filter (!·.contains ':')
  if modules.isEmpty || declared.any (fun (kind, _) => kind != "decision" && !relationKinds.contains kind) then
    IO.eprintln "usage: specification_obligations.lean MODULE... determinate:NAME... total:NAME... total_determinate:NAME... decision:NAME..."
    return 2
  searchPathRef.set (← addSearchPathFromEnv {})
  enableInitializersExecution
  let env ← importModules (modules.toArray.map ({ module := ·.toName })) {} (trustLevel := 0) (loadExts := true)
  let ctx : Core.Context := { fileName := "<specification_obligations>", fileMap := default, maxHeartbeats := 0 }
  for (kind, name) in declared do
    let (lines, _) ← (describe kind name.toName).run'.toIO ctx { env }
    for line in lines do IO.println line.compress
  let decisions := (declared.filter (·.1 == "decision")).length
  IO.println (Json.mkObj [("k", "obliged"), ("relations", declared.length - decisions), ("decisions", decisions)]).compress
  return 0
