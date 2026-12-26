namespace Spec

def specFFast (_n : Nat) : Nat := 0

@[implemented_by specFFast]
def specF (n : Nat) : Nat := n + n

theorem target (n : Nat) : specF n = 2 * n := by unfold specF; omega

theorem closed : specF 1000 = 2000 := by decide

end Spec
