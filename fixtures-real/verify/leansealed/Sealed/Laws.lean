module

public import Sealed.Counter

public section

namespace Sealed

theorem Counter.value_two : value (step (step zero)) = 2 := by
  rw [value_step, value_step, value_zero]

end Sealed
