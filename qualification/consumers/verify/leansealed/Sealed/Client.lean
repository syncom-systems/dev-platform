module

public import Sealed.Laws

public section

namespace Sealed

/-- Another library, with the same top-level name: what it proves rests on the counter's laws. -/
theorem three : Counter.value (.step (.step (.step .zero))) = 3 := by
  rw [Counter.value_step, Counter.value_two]

end Sealed
