import ProofGate.Facts
import ProofGate.Sha256

/-! The lines a suite's two recorded files hold: what each registered theorem states, and what every definition and
inductive type is. A change to either is a change to the claim. -/

namespace ProofGate

def separator : String := String.singleton (Char.ofNat 0x1f)

def digest (parts : List String) (digits : Nat) : String :=
  ((Sha256.hex (separator.intercalate parts)).take digits).toString

/-- A digest that starts with the shape, then covers the shape and what Lean prints. -/
def shaped (kind shape : String) (parts : List String) : String :=
  s!"{shape}-{digest (kind :: shape :: parts) 12}"

/-- `text`, a run of characters with no space or parenthesis, up to and including its last `.match_<n>`
replaced by `match`. -/
def withoutMatcherName (run : String) : String := Id.run do
  let pieces := run.splitOn ".match_"
  for taken in (List.range pieces.length).reverse do
    if taken == 0 then return run
    let before := ".match_".intercalate (pieces.take taken)
    let after := ".match_".intercalate (pieces.drop taken)
    let rest := after.toList.dropWhile Char.isDigit
    if before != "" && rest.length < after.length then return "match" ++ String.ofList rest
  return run

/-- Lean names a matcher after the first declaration that needed it, so its name is left out. The shape of the
statement says which matcher it is. -/
def withoutMatcherNames (text : String) : String := Id.run do
  if (text.splitOn ".match_").length == 1 then return text
  let mut out := ""
  let mut run := ""
  for c in text.toList do
    if c.isWhitespace || c == '(' || c == ')' then
      out := (out ++ withoutMatcherName run).push c
      run := ""
    else run := run.push c
  return out ++ withoutMatcherName run

/-- A private declaration's name as its file writes it: Lean keeps it as `_private.<module>.0.<name>`. -/
def asWritten (name : String) : String :=
  let mark := "_private."
  if !name.startsWith mark then name else
  match ((name.drop mark.length).toString).splitOn ".0." with
  | _ :: rest@(_ :: _) => ".0.".intercalate rest
  | _ => name

/-- One line per registered theorem (name, digest, statement), and the registered names that are no theorem somebody
wrote. The digest covers the shape of the statement (environment_facts.lean), the statement as Lean prints it, and the
same with every implicit argument and universe written out. -/
def statementLines (facts : Facts) (registered : Array String) : Array String × Array String := Id.run do
  let mut lines := #[]
  let mut problems := #[]
  for name in distinct registered do
    match facts.find? name with
    | none => problems := problems.push s!"registered theorem {name} is not in the suite"
    | some decl =>
      if decl.kind != "theorem" || decl.auxiliary then
        problems := problems.push s!"registered name {name} is not a theorem somebody wrote"
      else
        let digest := shaped "statement" decl.shape [decl.statement, withoutMatcherNames decl.explicit]
        lines := lines.push s!"{name}\t{digest}\t{decl.statement}"
  return (lines, problems)

def isComputing (decl : Decl) : Bool := decl.kind == "definition" && !decl.proof

/-- The generated definitions a definition's body names, and those they name in turn. -/
partial def generatedClosure (facts : Facts) (decl : Decl) : Std.HashSet String :=
  let rec go (pending : List String) (seen : Std.HashSet String) : Std.HashSet String :=
    match pending with
    | [] => seen
    | name :: rest =>
      match facts.find? name with
      | some generated =>
        if seen.contains name || generated.kind != "definition" then go rest seen
        else go (generated.internals.toList ++ rest) (seen.insert name)
      | none => go rest seen
  go decl.internals.toList {}

/-- `name` is `<lemma>._sparseCasesOn_<n>`: the case analysis Lean writes out for a splitter it states. -/
def madeForALemma (facts : Facts) (name : String) : Bool :=
  match (name.splitOn ".").reverse with
  | last :: holder@(_ :: _) =>
    last.startsWith "_sparseCasesOn_" &&
      ((facts.find? (".".intercalate holder.reverse)).map (·.generatedLemma)).getD false
  | _ => false

def definitionLine (decl : Decl) : String :=
  s!"{decl.name}\t{shaped "definition" decl.shape [decl.type, decl.erased]}"

/-- One line per definition and inductive type that is not part of another one: name and digest.

A definition's digest covers the shape of its value (environment_facts.lean: proofs erased, generated definitions such
as matchers counted by their own shape and not by their name) and its type and value as Lean prints them. An inductive
type's covers its constructors, their types, and every definition carried under its name or a constructor's. A
generated definition covered by neither has a line of its own, so a definition named only in a statement is recorded
whatever it is called. Without a line: matchers and the lemmas Lean states by itself, the helpers Lean makes for such a
lemma, and what belongs to a proof. -/
def definitionLines (facts : Facts) : Array String := Id.run do
  let mut ownerOfConstructor : Std.HashMap String String := {}
  for decl in facts.decls do
    for c in decl.constructors do ownerOfConstructor := ownerOfConstructor.insert c.name decl.name
  for decl in facts.decls do
    for c in decl.constructors do ownerOfConstructor := ownerOfConstructor.insert c.written decl.name
  let mut carried : Std.HashMap String (Array Decl) := {}
  for decl in facts.decls do
    if decl.auxiliary && isComputing decl then
      if let some root := decl.root then
        let owner := ownerOfConstructor.getD root root
        carried := carried.insert owner ((carried.getD owner #[]).push decl)
  let mut lines := #[]
  let mut covered : Std.HashSet String := {}
  for decl in facts.decls do
    if decl.auxiliary then continue
    if isComputing decl then
      covered := (generatedClosure facts decl).fold (·.insert ·) covered
      lines := lines.push (definitionLine decl)
    else if decl.kind == "inductive" then
      let mut parts := decl.constructors.toList.flatMap fun c => [c.written, c.type]
      -- facts.decls is in the order of names and the sort is stable, so equal written names keep that order
      let derived := (carried.getD decl.name #[]).toList.mergeSort fun a b => asWritten a.name ≤ asWritten b.name
      for one in derived do
        parts := parts ++ [asWritten one.name, one.type, one.shape]
        covered := covered.insert one.name
      lines := lines.push s!"{decl.name}\t{digest ("inductive" :: parts) 20}"
  for decl in facts.decls do
    let alone := decl.auxiliary && isComputing decl && !covered.contains decl.name
    let ofAProof := match facts.rootOf decl with
      | some root => root.kind == "theorem" || (root.kind == "definition" && root.proof)
      | none => false
    if alone && !decl.matcher && !decl.generatedLemma && !ofAProof && !madeForALemma facts decl.name then
      lines := lines.push (definitionLine decl)
  return sorted lines

end ProofGate
