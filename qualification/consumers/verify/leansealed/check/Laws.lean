module

public import Sealed.Client

/-- What a client can do: it reasons with the laws. -/
theorem four (c : Sealed.Counter) : (c.step.step).value = c.value + 2 := by
  rw [Sealed.Counter.value_step, Sealed.Counter.value_step]
