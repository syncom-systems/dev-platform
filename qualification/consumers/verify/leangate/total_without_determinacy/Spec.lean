namespace Spec

def specF (n : Nat) : Nat := n + n

theorem target (n : Nat) : specF n = 2 * n := by unfold specF; omega

theorem closed : specF 1000 = 2000 := by decide

def Near (n m : Nat) : Prop := m = n ∨ m = n + 1

theorem Near.total (n : Nat) : ∃ m, Near n m := ⟨n, .inl rfl⟩

theorem Near.related_somewhere : ∃ (n m : Nat), Near n m := ⟨0, 0, .inl rfl⟩

end Spec
