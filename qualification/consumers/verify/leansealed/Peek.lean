module

public import Sealed.Client

public section

namespace Sealed

/-- Takes a counter apart with the eliminator Lean generates, though its constructor is private. -/
theorem peeked (c : Counter) : ∃ d : Counter, d = c := by
  cases c
  exact ⟨_, rfl⟩

/-- An honest declaration in the same module: it is not rejected. -/
theorem honest : Counter.value .zero = 0 := Counter.value_zero

end Sealed
