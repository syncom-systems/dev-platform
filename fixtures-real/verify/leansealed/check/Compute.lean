module

public import Sealed.Client

/-- What a client cannot do: it computes through a body it does not see. -/
theorem computed : Sealed.Counter.value (.step .zero) = 1 := by decide
