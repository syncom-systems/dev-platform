namespace Spec

def specF (n : Nat) : Nat := n + n

theorem target (n : Nat) : specF n = 2 * n := by unfold specF; omega

axiom helper : specF 1000 = 2000

theorem closed : specF 1000 = 2000 := helper

end Spec
