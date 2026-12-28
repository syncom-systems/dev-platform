module

public import Sealed.Counter
import all Sealed.Counter

public section

namespace Sealed

/-- Reads the representation, so it needs the private parts of `Sealed.Counter`. -/
theorem zero_doubled : (Counter.step .zero).value = 1 := by
  simp [Counter.value, Counter.step, Counter.zero]

end Sealed
