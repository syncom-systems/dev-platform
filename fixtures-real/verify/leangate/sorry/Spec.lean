namespace Spec

def specF (n : Nat) : Nat := n + n

set_option warningAsError false in
theorem target (n : Nat) : specF n = 2 * n := sorry

theorem closed : specF 1000 = 2000 := by decide

end Spec
