import Lean

/-! The check that the counter's library carries: no module but the counter's own depends on how a counter is made.
Sealing hides the constructor and the bodies. It does not hide the eliminators Lean generates for the type. -/

open Lean Elab Command

/-- What a client may name of the counter. -/
def allowed : List Name :=
  [`Sealed.Counter, `Sealed.Counter.zero, `Sealed.Counter.step, `Sealed.Counter.value, `Sealed.Counter.value_zero,
   `Sealed.Counter.value_step, `Sealed.Counter.value_two]

def expressions : ConstantInfo → List Expr
  | .defnInfo v => [v.type, v.value]
  | .thmInfo v => [v.type, v.value]
  | .opaqueInfo v => [v.type, v.value]
  | c => [c.type]

elab "#check_counter_clients " modules:ident+ : command => do
  let env ← getEnv
  let mut refused : Nat := 0
  for (name, constant) in env.constants.map₁.toList do
    let some index := env.getModuleIdxFor? name | continue
    let declaredIn := env.header.moduleNames[index.toNat]!
    if declaredIn == `Sealed.Counter || !(modules.any (·.getId == declaredIn)) then continue
    for used in (expressions constant).flatMap (·.getUsedConstants.toList) do
      if (`Sealed.Counter).isPrefixOf ((privateToUserName? used).getD used) && !allowed.contains used then
        IO.println s!"consumer: REJECTED {name} uses {used}"
        refused := refused + 1
        break
  if refused > 0 then throwError "{refused} declarations depend on how a counter is made"
  IO.println "consumer: ok"
