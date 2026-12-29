namespace Spec

def specF (n : Nat) : Nat := n + n

theorem target (n : Nat) : specF n = 2 * n := by unfold specF; omega

theorem closed : specF 1000 = 2000 := by decide

set_option genCtorIdx false in
inductive Colour
  | red
  | green

unsafe def Colour.ctorIdx._impl (_c : Colour) : Nat := 7

/-- A program of somebody's own under the name of the one Lean derives. -/
@[implemented_by Colour.ctorIdx._impl]
def Colour.ctorIdx (c : Colour) : Nat := Colour.casesOn (motive := fun _ => Nat) c 0 1

end Spec
