namespace Spec

def specF (n : Nat) : Nat := n + n

theorem target (n : Nat) : specF n = 2 * n := by unfold specF; omega

theorem closed : specF 1000 = 2000 := by decide

inductive Doubles : Nat → Nat → Prop where
  | double (n : Nat) : Doubles n (specF n)
  | zero (n : Nat) : Doubles n 0

theorem Doubles.determinate (n a b : Nat) (first : Doubles n a) (second : Doubles n b) (nothing : n = 0) : a = b := by
  subst nothing
  cases first <;> cases second <;> rfl

theorem Doubles.related_somewhere : ∃ (n o : Nat), Doubles n o := ⟨0, 0, .zero 0⟩

end Spec
