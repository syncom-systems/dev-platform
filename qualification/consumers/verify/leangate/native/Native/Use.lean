module

public import Native.Model

public section

namespace Native

theorem next_twice (n : Nat) : next (twice n) = 2 * n + 1 := by rw [twice_eq]; rfl

end Native
