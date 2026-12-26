namespace Spec

def specF (n : Nat) : Nat := n + n

theorem target (n : Nat) : specF n = 2 * n := by unfold specF; omega

theorem closed : specF 1000 = 2000 := by decide

def Chosen (_ : Empty) (n : Nat) : Prop := n = 0

theorem Chosen.total (nothing : Empty) : ∃ n, Chosen nothing n := nomatch nothing

end Spec
