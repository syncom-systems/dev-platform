namespace Spec

def specF (n : Nat) : Nat := n + n

theorem target (n : Nat) : specF n = 2 * n := by unfold specF; omega

theorem closed : specF 1000 = 2000 := by decide

inductive Never : Nat → Nat → Prop

theorem Never.determinate (n a b : Nat) (first : Never n a) (_ : Never n b) : a = b := nomatch first

end Spec
