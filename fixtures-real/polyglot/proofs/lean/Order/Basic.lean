namespace Order

def before (a b : Nat) : Bool := a < b

theorem antisymmetric (a b : Nat) : ¬ (before a b = true ∧ before b a = true) := by
  intro ⟨h1, h2⟩
  simp [before] at h1 h2
  omega

end Order
