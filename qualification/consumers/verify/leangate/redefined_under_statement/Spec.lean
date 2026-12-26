namespace Spec

def specF (n : Nat) : Nat := 2 * n

theorem target (n : Nat) : specF n = 2 * n := rfl

theorem closed : specF 1000 = 2000 := by decide

end Spec
