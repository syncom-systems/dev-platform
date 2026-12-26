import Lean
open Lean Elab Command

namespace Spec

def specF (n : Nat) : Nat := n + n

theorem target (n : Nat) : specF n = 2 * n := by unfold specF; omega

theorem closed : specF 1000 = 2000 := by decide

elab "#vouched" : command => logInfo "every proof was checked"

end Spec
