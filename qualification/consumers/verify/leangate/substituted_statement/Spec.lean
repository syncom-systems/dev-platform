namespace Spec

def specF (n : Nat) : Nat := n + n

theorem target (n : Nat) : specF n = specF n := rfl

theorem closed : specF 1000 = 2000 := by decide

end Spec
