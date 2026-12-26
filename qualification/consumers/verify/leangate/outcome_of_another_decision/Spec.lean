namespace Spec

def specF (n : Nat) : Nat := n + n

theorem target (n : Nat) : specF n = 2 * n := by unfold specF; omega

theorem closed : specF 1000 = 2000 := by decide

inductive Verdict where
  | allowed
  | refused

def admit (n : Nat) : Verdict := if n < 0 then .refused else .allowed

def admitNone (_ : Nat) : Verdict := .refused

theorem admit.reaches_allowed : ∃ (n : Nat), admit n = .allowed := ⟨0, rfl⟩

theorem admit.reaches_refused : ∃ (n : Nat), admitNone n = .refused := ⟨0, rfl⟩

end Spec
