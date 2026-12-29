import Lean

/-!
Facts about compiled Lean modules, read from the environment Lean builds when it loads them.

`lean --run environment_facts.lean M1 M2 ...` loads the named modules (and what they import) from `LEAN_PATH`,
which must name the toolchain's library too, and prints one JSON object per line:

  {"k":"module","name":M,"native":b,"opens":[N…],"imports":[N…]}   each named module that was loaded: whether
                                   it is a file of Lean's module system, the modules it reads in full
                                   (`import all`), and every module its header imports
  {"k":"decl", ...}                each constant a named module declares
  {"k":"facts","modules":n,"decls":n}   the last line; its absence means the run did not finish

A `decl` line carries the constant's name, module and kind, and by kind:

  theorem      the axioms its proof depends on (`axioms`), the inductive types whose constructors its statement
               applies (`denotes`; a definition has the same of its type), the shape of its statement (`shape`, as for a definition's value) and, unless Lean generated it, its statement as Lean
               prints it (`statement`), the same with every implicit argument written (`explicit`), and, when it
               equates a constant applied to its bound variables with a term, that constant and the shape of
               the term as a function of them (`equates`), and whether its statement has a variable or a
               hypothesis (`general`: a `∀` or an implication occurs in the statement, at its head or inside
               it, a function type not counted; false for a statement about given terms only)
  definition   its type and value as Lean prints them (`type`, `value`), the value with its proofs erased as Lean
               prints it (`erased`), the shape of the value (`shape`, see "The shape of a definition"), the axioms it depends on, the inductive types whose constructors its value applies
               (`constructs`), whether a `∀` or an implication occurs in its type (`general`, read for a definition
               that is a proof), whether its body is in the public part of its module (`exposed`: always in a
               file that is not of the module system, and where it is `@[expose]`d in one that is), the inductive types its result type names (`returns`)
               and those its argument types name (`takes`), whether it is the projection of a structure field
               (`projection`), whether that result
               is a proposition (`proposition`), whether the definition is itself a proof (`proof`), the written constants of the named modules its value names (`uses`), and
               whether it is an instance or part of one (`instance`), and, where the constant itself is a declared
               instance, the class it is an instance of (`instance_of`, else null)
  inductive    its constructors with their types, whether it is a structure, and per constructor its name as
               written (`written`), whether it is `private`, and the
               inductive types whose constructors its type applies
  any          whether it has a place in a source file (`placed`: Lean records where a declaration somebody wrote
               stands, and records nothing for what it derives: recursors, `noConfusion`, `ctorIdx`, the default
               of a field, a matcher, an equation lemma), whether Lean generated it judged by its name
               (`auxiliary`), the written constant it was generated for (`root`;
               itself when written, null when there is none), whether it is a matcher or an eliminator Lean
               derives from an inductive type (`casesOn`, `recOn`, `noConfusion`, a recursor), whether it is a
               lemma Lean states by itself about a match or a definition (`lemma`), the generated
               constants its body names (`internals`), and what makes a constant something other than a checked definition: `axiom`, `opaque`, `unsafe`,
               `partial`, `implemented_by`, `extern`; or, in place of `implemented_by` and `unsafe`,
               `constructor_tag` for the program Lean derives for `T.ctorIdx` (`readsConstructorTag`)

The file judges nothing. What is allowed is decided by the reader of these lines.
-/

open Lean Meta

namespace EnvironmentFacts

abbrev AxiomCache := Std.HashMap Name (Array Name)

def bodyOf? : ConstantInfo → Option Expr
  | .defnInfo v => some v.value
  | .thmInfo v => some v.value
  | .opaqueInfo v => some v.value
  | _ => none

def merge (a b : Array Name) : Array Name :=
  b.foldl (fun acc n => if acc.contains n then acc else acc.push n) a

/-- The inductive types declared together with `n`, if `n` is one of them, one of their constructors or one
of their recursors. They refer to each other, so their axioms are computed as one. -/
def blockOf (env : Environment) (n : Name) : Option (List Name) :=
  match env.find? n with
  | some (.inductInfo v) => some v.all
  | some (.ctorInfo v) => match env.find? v.induct with
    | some (.inductInfo i) => some i.all
    | _ => none
  | some (.recInfo v) => some v.all
  | _ => none

/-- Every constant of a block of inductive types: the types, their constructors, their recursors. -/
def blockMembers (env : Environment) (all : List Name) : Array Name := Id.run do
  let mut out : Array Name := #[]
  for t in all do
    out := out.push t
    if let some (.inductInfo v) := env.find? t then
      out := out ++ v.ctors.toArray
    if env.contains (t ++ `rec) then out := out.push (t ++ `rec)
  return out

def directUses (ci : ConstantInfo) : Array Name := Id.run do
  let mut used := ci.type.getUsedConstants
  if let some body := bodyOf? ci then used := used ++ body.getUsedConstants
  if let .recInfo v := ci then
    for rule in v.rules do used := used ++ rule.rhs.getUsedConstants
  return used

/-- The axioms a constant depends on, through types, values, constructors and recursors.

Outside a block of inductive types the checked constants of an environment refer only to earlier ones, so
the result of a constant is complete when it is stored. A block is one node of that order. The only other
constants that refer to themselves are the `_unsafe_rec` copies the compiler keeps of recursive
definitions; the placeholder stored before descending ends that recursion, and no checked constant can
name such a copy. -/
partial def axiomsOf (env : Environment) (n : Name) : StateM AxiomCache (Array Name) := do
  let node := match blockOf env n with
    | some (first :: _) => first
    | _ => n
  if let some known := (← get)[node]? then return known
  let members := match blockOf env n with
    | some all => blockMembers env all
    | none => #[n]
  modify (·.insert node #[])
  let mut found : Array Name := #[]
  for m in members do
    let some ci := env.find? m | continue
    if ci matches .axiomInfo _ then found := found.push m
    for u in directUses ci do
      if !members.contains u then found := merge found (← axiomsOf env u)
  modify (·.insert node found)
  return found

def oneLine (s : String) : String :=
  " ".intercalate ((s.splitOn "\n").map (·.trimAscii.toString) |>.filter (· ≠ ""))

def printed (e : Expr) (explicit : Bool := false) : MetaM String := do
  let opts (o : Options) : Options :=
    let o := o.set `format.width (1000000 : Nat)
    let o := o.set `pp.fullNames true
    let o := o.set `pp.deepTerms true
    let o := o.set `pp.maxSteps (100000000 : Nat)
    let o := o.set `pp.oneline false
    if explicit then (o.set `pp.explicit true).set `pp.universes true else o
  let f ← withOptions opts (ppExpr e)
  return oneLine (f.pretty 1000000)

/-- The inductive types whose constructors `e` names. -/
def constructed (env : Environment) (e : Expr) : Array Name :=
  e.getUsedConstants.foldl (init := #[]) fun acc c =>
    match env.find? c with
    | some (.ctorInfo v) => if acc.contains v.induct then acc else acc.push v.induct
    | _ => acc

/-- Whether a constant of this type is a type or a family of types (`Sec : Type`, `Table : Nat → Type`). -/
partial def familyOfTypes : Expr → Bool
  | .forallE _ _ body _ => familyOfTypes body
  | .mdata _ body => familyOfTypes body
  | .sort _ => true
  | _ => false

/-- The inductive types `e` names, by themselves or through a definition that stands for a type
(`abbrev Sec := Owner World` names `Owner` and `World`). -/
partial def named (env : Environment) (e : Expr) : Array Name :=
  let rec go (pending : List Name) (seen : NameSet) (acc : Array Name) : Array Name :=
    match pending with
    | [] => acc
    | c :: rest =>
      if seen.contains c then go rest seen acc else
      match env.find? c with
      | some (.inductInfo _) => go rest (seen.insert c) (acc.push c)
      | some (.defnInfo v) =>
        if familyOfTypes v.type then go (v.value.getUsedConstants.toList ++ rest) (seen.insert c) acc
        else go rest (seen.insert c) acc
      | _ => go rest (seen.insert c) acc
  go e.getUsedConstants.toList {} #[]

/-- The inductive types the argument types of `type` name. -/
partial def taken (env : Environment) (type : Expr) : Array Name :=
  match type with
  | .forallE _ domain body _ => merge (named env domain) (taken env body)
  | .mdata _ body => taken env body
  | _ => #[]

def numbered (component stem : String) : Bool :=
  component.startsWith stem && (component.drop stem.length).any Char.isDigit

def generatedSuffixes : List String :=
  ["eq_def", "eq_unfold", "splitter", "congr_eq", "congr_simp", "fun_cases", "fun_cases_unfolding", "fun_induct",
    "fun_induct_unfolding", "induct", "induct_unfolding", "mutual_induct", "mutual_induct_unfolding"]

/-- A name component only Lean's generators use: `_unary`, `match_1`, `proof_2`, `eq_1`, `eq_def`, `splitter`,
`fun_cases`, `induct` and the like. -/
def generatedComponent (component : String) : Bool :=
  component.startsWith "_" || numbered component "match_" || numbered component "proof_" ||
    numbered component "eq_" || numbered component "hcongr_" || numbered component "congr_eq_" ||
    generatedSuffixes.contains component

def generatedName : Name → Bool
  | .anonymous => false
  | .str p component => generatedComponent component || generatedName p
  | .num p _ => generatedName p

/-- A constant Lean generated for a declaration, not one somebody wrote: a matcher, a splitter, an equation
lemma, a recursor, a part of a proof and the like. A private name is judged by the name its author gave it.
The judgement is by name, so it can be wrong about a declaration somebody named that way; nothing is
exempted by it (the reader of the facts checks generated constants like written ones), it only decides to
which written declaration a finding is attributed. -/
def auxiliary (env : Environment) (n : Name) : Bool :=
  generatedName (privateToUserName n) || isAuxRecursor env n || isNoConfusion env n || isRecCore env n ||
    (Meta.Match.Extension.getMatcherInfo? env n).isSome || Meta.Match.isMatchEqnTheorem env n || isReservedName env n

def eliminatorNames : List String :=
  ["rec", "recOn", "casesOn", "brecOn", "binductionOn", "below", "ibelow", "noConfusion", "noConfusionType", "ctorElim",
    "ctorElimType"]

/-- An eliminator Lean derives from an inductive type, told by what it is and not by a record a metaprogram
could write: a recursor, or one of the fixed names under an inductive type. -/
def eliminator (env : Environment) (n : Name) : Bool :=
  isRecCore env n || match n with
    | .str p last => eliminatorNames.contains last && (env.find? p matches some (.inductInfo _)) &&
        (isAuxRecursor env n || isNoConfusion env n)
    | _ => false

def privatePart : Name → Option Name
  | .anonymous => none
  | n@(.num p 0) => if p.getRoot == `_private then some n else privatePart p
  | .num p _ => privatePart p
  | .str p _ => privatePart p

/-- The written constant a generated one was generated for: the longest part of its name, from the front,
that somebody wrote (in the named modules or in the toolchain). A written constant is its own root. -/
def rootOf (env : Environment) (n : Name) : Option Name := Id.run do
  let hidden := privatePart n
  let mut candidate := privateToUserName n
  while !candidate.isAnonymous do
    for real in [some candidate, hidden.map (· ++ candidate)] do
      if let some real := real then
        if env.contains real && !auxiliary env real then return some real
    candidate := candidate.getPrefix
  return none

/-- The generated constants `e` names: what a proof that takes a definition apart leaves behind. -/
def internals (env : Environment) (e : Expr) : Array Name :=
  e.getUsedConstants.foldl (init := #[]) fun acc c =>
    if auxiliary env c && !acc.contains c then acc.push c else acc

/-- The constant, or a namespace it sits in, is an instance: `instReprEvent.repr` is part of `instReprEvent`. -/
def ofInstance (env : Environment) : Name → Bool
  | .anonymous => false
  | n@(.str p _) => Meta.isInstanceCore env n || ofInstance env p
  | n@(.num p _) => Meta.isInstanceCore env n || ofInstance env p

/-- The class a declared instance is an instance of: the head of its type under its arguments, where the
constant itself is in Lean's table of instances (`instDecidableEqSys : DecidableEq Sys` gives `DecidableEq`).
A definition that only sits in an instance's namespace is not one. -/
partial def instanceOf (env : Environment) (n : Name) (type : Expr) : Option Name :=
  let rec head : Expr → Option Name
    | .forallE _ _ body _ => head body
    | .mdata _ body => head body
    | e => e.getAppFn.constName?
  if Meta.isInstanceCore env n then head type else none

/-! ## The shape of a definition

A digest of what a definition computes that does not move when Lean names its helpers differently. Two
compilations of the same source can differ in which matcher a `match` is compiled to (`f.match_1`, or one
made earlier for another definition and shared), in how nested proofs are numbered (`_proof_3`) and in
whether a nested proof is a constant of its own or stays in the term. None of that changes the function. So:

  - a proof is erased, whatever it is (the term around it fixes what it proves);
  - a generated definition of the named modules (a matcher, the helper of a recursion) counts by its own
    shape, not by its name;
  - every other constant counts by its name, read without the mark of a `private` declaration; a private
    definition of the named modules counts by that name and by its own shape, since two modules can each
    have a private definition of one name;
  - a number counts by its digits (Lean's own hash of a number is the number modulo 2^64);
  - binder names do not count.
-/

abbrev ShapeCache := Std.HashMap Name UInt64

def proofToken : Expr := .const `EnvironmentFacts.erasedProof []

/-- `e` with every proof in it replaced by one token. -/
def eraseProofs (e : Expr) : MetaM Expr :=
  Meta.transform e (pre := fun sub => do
    if (← Meta.isProof sub) then return .done proofToken else return .continue)

partial def shapeOfExpr (env : Environment) (within : Name → Bool) (e : Expr) :
    StateT (Std.HashMap Expr UInt64) (StateT ShapeCache MetaM) UInt64 := do
  if let some known := (← get)[e]? then return known
  let go := shapeOfExpr env within
  let h ← match e with
    | .bvar i => pure (mixHash 1 (hash i))
    | .sort l => pure (mixHash 2 (hash l))
    | .const n ls =>
      let named := mixHash 4 (mixHash (hash (privateToUserName n)) (hash ls))
      let user := privateToUserName n
      if within n && (generatedName user || user != n) then
        match env.find? n with
        | some (.defnInfo v) =>
          let k ← match (← getThe ShapeCache)[n]? with
            | some k => pure k
            | none =>
              modifyThe ShapeCache (·.insert n 0)
              let type ← eraseProofs v.type
              let value ← eraseProofs v.value
              let k := mixHash (← (shapeOfExpr env within type).run' {}) (← (shapeOfExpr env within value).run' {})
              modifyThe ShapeCache (·.insert n k)
              pure k
          if generatedName user then pure (mixHash 3 (mixHash k (hash ls))) else pure (mixHash 13 (mixHash k named))
        | _ => pure named
      else pure named
    | .app f a => pure (mixHash 5 (mixHash (← go f) (← go a)))
    | .lam _ t b _ => pure (mixHash 6 (mixHash (← go t) (← go b)))
    | .forallE _ t b _ => pure (mixHash 7 (mixHash (← go t) (← go b)))
    | .letE _ t v b _ => pure (mixHash 8 (mixHash (← go t) (mixHash (← go v) (← go b))))
    | .lit (.natVal n) => pure (mixHash 9 (hash (toString n)))
    | .lit (.strVal t) => pure (mixHash 14 (hash t))
    | .mdata _ b => go b
    | .proj s i b => pure (mixHash 10 (mixHash (hash (privateToUserName s)) (mixHash (hash i) (← go b))))
    | .fvar _ => pure 11
    | .mvar _ => pure 12
  modify (·.insert e h)
  return h

/-- Whether a `∀` or an implication occurs in the statement `e`, at its head or inside it. A function type is not
one: `∃ f : Nat → Nat, …` is a statement about given terms as long as nothing in it is said of every value. -/
def quantified (e : Expr) : MetaM Bool := do
  let found ← IO.mkRef false
  Meta.forEachExpr e fun sub => do
    if sub.isForall && (← Meta.isProp sub) then found.set true
  found.get

/-- The splitter of a matcher: `<matcher>.splitter`. Lean reserves the name for a public matcher. The
matcher of a definition whose body is not exposed has a private name, and a module that needs its splitter
makes it under a private name of its own; `matcher` says whether a name, without its private mark, is that
of a matcher. A definition somebody wrote under such a name has a place in a source file (`placed`) and is
not taken for one. -/
def splitterOfAMatcher (matcher : Name → Bool) (n : Name) : Bool :=
  match privateToUserName n with
  | .str p "splitter" => matcher p
  | _ => false

/-- The shape of `e`, as sixteen hexadecimal digits. -/
def shapeOf (env : Environment) (within : Name → Bool) (e : Expr) : StateT ShapeCache MetaM String := do
  let erased ← eraseProofs e
  let h ← (shapeOfExpr env within erased).run' {}
  let digits := (Nat.toDigits 16 h.toNat)
  return String.ofList (List.replicate (16 - digits.length) '0' ++ digits)

/-- For a theorem `∀ xs, f xs = rhs` where `f` is a constant applied to exactly the bound variables, in
order: `f` and the shape of `fun xs => rhs`. That shape is the shape of a definition whose body is `rhs`. -/
def equated (env : Environment) (within : Name → Bool) (statement : Expr) :
    StateT ShapeCache MetaM (Option (Name × String)) := do
  let found ← Meta.forallTelescope statement fun xs body => do
    let some (_, lhs, rhs) := body.eq? | return none
    let .const f _ := lhs.getAppFn | return none
    if lhs.getAppArgs != xs then return none
    return some (f, ← Meta.mkLambdaFVars xs rhs)
  match found with
  | some (f, lambda) => return some (f, ← shapeOf env within lambda)
  | none => return none

def names (xs : Array Name) : Json :=
  Json.arr ((xs.map toString).qsort (· < ·) |>.map Json.str)

/-- Whether `T.ctorIdx` and the program attached to it are the ones Lean derives for an inductive type `T` with several
constructors: the function gives each constructor its position, and the program reads the constructor's tag, which is
that position. Both bodies are compared whole, so it does not matter who wrote them. -/
def readsConstructorTag (env : Environment) (type : Name) : Bool := Id.run do
  let some (.inductInfo t) := env.find? type | return false
  let some (.defnInfo index) := env.find? (.str type "ctorIdx") | return false
  let some (.defnInfo program) := env.find? (.str index.name "_impl") | return false
  if t.numCtors < 2 || Compiler.LCNF.isRuntimeBuiltinType type then return false
  if Compiler.getImplementedBy? env index.name != some program.name || program.type != index.type then return false
  let cases := index.value.getLambdaBody
  let arguments := cases.getAppArgs
  let before := t.numParams + 1 + t.numIndices
  let positions := (arguments.extract (before + 1) arguments.size).map (·.getLambdaBody)
  let tag := program.value.getLambdaBody
  return cases.isAppOf (mkCasesOnName type) && arguments[before]? == some (.bvar 0) &&
    positions == (Array.range t.numCtors).map mkRawNatLit &&
    tag.isAppOfArity ``getObjTagNat 2 && tag.appArg! == .bvar 0

def markers (env : Environment) (n : Name) (ci : ConstantInfo) : Array String := Id.run do
  let mut out : Array String := #[]
  let derived := match n with
    | .str (.str type "ctorIdx") "_impl" | .str type "ctorIdx" => readsConstructorTag env type
    | _ => false
  if derived then out := out.push "constructor_tag"
  if ci matches .axiomInfo _ then out := out.push "axiom"
  if ci matches .opaqueInfo _ then out := out.push "opaque"
  if ci matches .quotInfo _ then out := out.push "quot"
  if ci.isUnsafe && !derived then out := out.push "unsafe"
  if ci.isPartial then out := out.push "partial"
  if (Compiler.getImplementedBy? env n).isSome && !derived then out := out.push "implemented_by"
  if isExtern env n then out := out.push "extern"
  return out

def kindOf : ConstantInfo → String
  | .axiomInfo _ => "axiom"
  | .defnInfo _ => "definition"
  | .thmInfo _ => "theorem"
  | .opaqueInfo _ => "opaque"
  | .quotInfo _ => "quot"
  | .inductInfo _ => "inductive"
  | .ctorInfo _ => "constructor"
  | .recInfo _ => "recursor"

/-- The constants of the named modules that `e` names and somebody wrote. -/
def written (env : Environment) (within : Name → Bool) (e : Expr) : Array Name :=
  e.getUsedConstants.foldl (init := #[]) fun acc c =>
    if within c && !auxiliary env c && !acc.contains c then acc.push c else acc

/-- What the file of a module says of itself: whether it is of the module system, the modules it reads in
full, the modules its header imports, and the definitions whose bodies its public part holds. -/
unsafe def headerOf (module : Name) : IO (Bool × Array Name × Array Name × Std.HashSet Name) := do
  let olean ← findOLean module
  let (exported, _) ← readModuleData olean
  if !exported.isModule then
    return (false, #[], exported.imports.map (·.module), exported.constNames.foldl (·.insert ·) {})
  let parts ← readModuleDataParts #[olean, olean.addExtension "server", olean.addExtension "private"]
  let some (full, _) := parts[2]? | throw (IO.userError s!"{olean}: the private part was not read")
  let mut bodies : Std.HashSet Name := {}
  for name in exported.constNames, info in exported.constants do
    if info matches .defnInfo _ then bodies := bodies.insert name
  let opened := (exported.imports ++ full.imports).foldl (init := #[]) fun acc i =>
    if i.importAll && !acc.contains i.module then acc.push i.module else acc
  let imported := (exported.imports ++ full.imports).foldl (init := #[]) fun acc i =>
    if acc.contains i.module then acc else acc.push i.module
  return (true, opened, imported, bodies)

def describe (env : Environment) (within : Name → Bool) (exposed : Name → Bool) (matcher : Name → Bool) (n : Name) (ci : ConstantInfo) (module : Name)
    (axioms : Array Name) : StateT ShapeCache MetaM Json := do
  let placed := (declRangeExt.find? (level := .server) env n).isSome
  let mut fields : List (String × Json) := [
    ("k", "decl"), ("name", toString n), ("module", toString module), ("kind", kindOf ci),
    ("markers", Json.arr ((markers env n ci).map Json.str)), ("axioms", names axioms),
    ("auxiliary", Json.bool (auxiliary env n)),
    ("root", match rootOf env n with | some r => Json.str (toString r) | none => Json.null),
    ("matcher", Json.bool (Meta.Match.Extension.getMatcherInfo? env n).isSome),
    ("placed", Json.bool placed),
    ("eliminator", Json.bool (eliminator env n)),
    ("lemma", Json.bool (Meta.Match.isMatchEqnTheorem env n || isReservedName env n || (splitterOfAMatcher matcher n && !placed))),
    ("internals", names ((bodyOf? ci).map (internals env) |>.getD #[]))]
  match ci with
  | .thmInfo v =>
    fields := fields ++ [("denotes", names (constructed env v.type)),
      ("shape", Json.str (← shapeOf env within v.type)), ("general", Json.bool (← quantified v.type))]
    if !auxiliary env n then
      fields := fields ++ [("statement", Json.str (← printed v.type)),
        ("explicit", Json.str (← printed v.type (explicit := true)))]
      if let some (f, shape) ← equated env within v.type then
        fields := fields ++ [("equates", Json.mkObj [("definition", toString f), ("shape", shape)])]
  | .defnInfo v =>
    let result := v.type.getForallBody
    fields := fields ++ [("type", Json.str (← printed v.type)), ("value", Json.str (← printed v.value)),
      ("shape", Json.str (← shapeOf env within v.value)), ("erased", Json.str (← printed (← eraseProofs v.value))),
      ("constructs", names (constructed env v.value)), ("denotes", names (constructed env v.type)),
      ("exposed", Json.bool (exposed n)),
      ("returns", names (named env result)), ("takes", names (taken env v.type)),
      ("projection", Json.bool (env.isProjectionFn n)), ("proposition", Json.bool result.isProp),
      ("proof", Json.bool (← Meta.isProp v.type)), ("general", Json.bool (← quantified v.type)), ("uses", names (written env within v.value)), ("instance", Json.bool (ofInstance env n)),
      ("instance_of", match instanceOf env n v.type with | some c => Json.str (toString c) | none => Json.null)]
  | .inductInfo v =>
    let mut ctors : Array Json := #[]
    for c in v.ctors do
      let some (.ctorInfo cv) := env.find? c | continue
      ctors := ctors.push (Json.mkObj [("name", toString c), ("written", toString (privateToUserName c)),
        ("private", Json.bool (privateToUserName c != c)), ("type", Json.str (← printed cv.type)),
        ("constructs", names (constructed env cv.type))])
    fields := fields ++ [("constructors", Json.arr ctors), ("structure", Json.bool (isStructure env n)),
      ("proposition", Json.bool v.type.getForallBody.isProp)]
  | _ => pure ()
  return Json.mkObj fields

end EnvironmentFacts

open EnvironmentFacts in
unsafe def main (args : List String) : IO UInt32 := do
  if args.isEmpty then
    IO.eprintln "usage: environment_facts.lean MODULE..."
    return 2
  searchPathRef.set (← addSearchPathFromEnv {})
  enableInitializersExecution
  let wanted := args.toArray.map String.toName
  let env ← importModules (wanted.map ({ module := · })) {} (trustLevel := 0) (loadExts := true)
  let moduleNames := env.header.moduleNames
  let mut bodies : Std.HashSet Name := {}
  for m in wanted do
    if moduleNames.contains m then
      let (native, opened, imported, own) ← headerOf m
      bodies := own.fold (·.insert ·) bodies
      IO.println (Json.mkObj [("k", "module"), ("name", toString m), ("native", Json.bool native),
        ("opens", names opened), ("imports", names imported)]).compress
  let mut decls : Array (Name × ConstantInfo × Name) := #[]
  let mut matchers : Std.HashSet Name := {}
  for (n, _) in env.constants.map₁ do
    if (Meta.Match.Extension.getMatcherInfo? env n).isSome then matchers := matchers.insert (privateToUserName n)
  for (n, ci) in env.constants.map₁ do
    let some idx := env.getModuleIdxFor? n | continue
    let module := moduleNames[idx.toNat]!
    if wanted.contains module then decls := decls.push (n, ci, module)
  decls := decls.qsort fun a b => toString a.1 < toString b.1
  let within (c : Name) : Bool :=
    match env.getModuleIdxFor? c with
    | some idx => wanted.contains moduleNames[idx.toNat]!
    | none => false
  let ctx : Core.Context := { fileName := "<environment_facts>", fileMap := default, maxHeartbeats := 0 }
  let mut cache : AxiomCache := {}
  let mut count := 0
  let mut shapes : ShapeCache := {}
  for (n, ci, module) in decls do
    let (axioms, cache') := (axiomsOf env n).run cache
    cache := cache'
    let ((json, shapes'), _) ← ((describe env within bodies.contains matchers.contains n ci module axioms).run shapes).run'.toIO ctx { env }
    shapes := shapes'
    IO.println json.compress
    count := count + 1
  IO.println (Json.mkObj [("k", "facts"), ("modules", wanted.size), ("decls", count)]).compress
  return 0
