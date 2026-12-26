namespace Spec

def specF (n : Nat) : Nat := n + n

structure Admissible where
  value : Nat
  small : value ≤ 10

theorem bounded (n : Nat) (small : n ≤ 10) : specF n ≤ 20 := by unfold specF; omega

theorem bounded.witness : ∃ (n : Nat), ∃ (_ : n ≤ 10), True := ⟨0, by decide, trivial⟩

theorem admitted (input : Admissible) : specF input.value ≤ 20 := by
  have := input.small
  unfold specF
  omega

theorem admitted.witness : ∃ (_ : Admissible), True := ⟨⟨0, by decide⟩, trivial⟩

end Spec
