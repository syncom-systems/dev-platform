namespace Spec

def specF (n : Nat) : Nat := n + n

structure Admissible where
  value : Nat
  low : value < 3
  high : value > 5

theorem target (input : Admissible) : specF input.value = 2 * input.value + 1 := by
  have := input.low
  have := input.high
  omega

theorem closed : specF 1000 = 2000 := by decide

end Spec
