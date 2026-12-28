module

public section

namespace Sealed

/-- A counter whose representation, a number twice as large, is nobody else's business. -/
structure Counter where
  private mk ::
  private doubled : Nat

namespace Counter

def zero : Counter := ⟨0⟩

def step (c : Counter) : Counter := ⟨c.doubled + 2⟩

def value (c : Counter) : Nat := c.doubled / 2

theorem value_zero : value zero = 0 := by simp [value, zero]

theorem value_step (c : Counter) : value (step c) = value c + 1 := by
  simp only [value, step]; omega

end Counter

end Sealed
