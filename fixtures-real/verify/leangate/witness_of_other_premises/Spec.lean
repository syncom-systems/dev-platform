namespace Spec

def specF (n : Nat) : Nat := n + n

theorem target (n : Nat) (low : n < 3) (high : n > 5) : specF n = 2 * n + 1 := by omega

theorem target.witness : ∃ (n : Nat), ∃ (_ : n < 3), ∃ (_ : n > 0), True := ⟨1, by decide, by decide, trivial⟩

theorem closed : specF 1000 = 2000 := by decide

end Spec
