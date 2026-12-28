import Sealed.Client

/-- Not a file of the module system: Lean gives it every part of what it imports, hidden bodies included. -/
theorem outside : Sealed.Counter.value (.step .zero) = 1 := by decide
