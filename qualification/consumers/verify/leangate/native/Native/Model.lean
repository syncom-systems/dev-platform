module

public section

namespace Native

def twice (n : Nat) : Nat := n + n

@[expose] def next (n : Nat) : Nat := n + 1

private def hidden (n : Nat) : Nat := 3 * n

def thrice (n : Nat) : Nat := hidden n

/-- An automatic parameter, whose tactic Lean stores as syntax. -/
structure Small where
  value : Nat
  small : value ≤ 10 := by decide

def three : Small := { value := 3 }

/-- A recursive derived instance: the compiler keeps a partial copy of its definition. -/
inductive Shape where
  | point
  | pair (left right : Shape)
  deriving Repr

theorem twice_eq (n : Nat) : twice n = 2 * n := by unfold twice; omega

end Native
