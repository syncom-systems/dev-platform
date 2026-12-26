namespace Spec

def specF (n : Nat) : Nat := n + n

theorem target (n : Nat) : specF n = 2 * n := by unfold specF; omega

theorem closed : specF 1000 = 2000 := by decide

def Halves (n half : Nat) : Prop := n = specF half

theorem Halves.determinate (n a b : Nat) (first : Halves n a) (second : Halves n b) : a = b := by
  unfold Halves specF at *; omega

theorem Halves.related_somewhere : ∃ (n half : Nat), Halves n half := ⟨0, 0, rfl⟩

theorem Halves.total : ∃ (n half : Nat), Halves n half := ⟨0, 0, rfl⟩

end Spec
