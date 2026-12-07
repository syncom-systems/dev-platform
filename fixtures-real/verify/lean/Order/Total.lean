import Order.Basic

namespace Order

theorem total (a b : Nat) : before a b = true ∨ before b a = true ∨ a = b := by
  simp [before]
  omega

end Order
