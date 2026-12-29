namespace Spec

/-- Lean attaches a program of its own to `Colour.ctorIdx`. -/
inductive Colour
  | red
  | green
  | blue

inductive Tree (α : Type) : Nat → Type
  | leaf (value : α) : Tree α 0
  | node {n : Nat} (left right : Tree α n) : Tree α (n + 1)

def next : Colour → Colour
  | .red => .green
  | .green => .blue
  | .blue => .red

theorem next_cycles (c : Colour) : next (next (next c)) = c := by cases c <;> rfl

theorem next_cycles.witness : ∃ (_ : Colour), True := ⟨.red, trivial⟩

end Spec
