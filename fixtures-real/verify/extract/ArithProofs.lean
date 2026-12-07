import Arith
open Aeneas Aeneas.Std Result

/-! Properties of the Rust functions, proved over the model Aeneas generated from them. -/

namespace arith

theorem max_spec (a b : Std.U32) : ∃ c, max a b = ok c ∧ a.val ≤ c.val ∧ b.val ≤ c.val := by
  unfold max
  split
  · exact ⟨a, rfl, le_refl _, by scalar_tac⟩
  · exact ⟨b, rfl, by scalar_tac, le_refl _⟩

end arith
