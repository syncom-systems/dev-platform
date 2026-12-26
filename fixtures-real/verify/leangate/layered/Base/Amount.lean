namespace Base

structure Amount where
  units : Nat
  bounded : units ≤ 1000

def Amount.capped (n : Nat) : Amount := ⟨min n 1000, Nat.min_le_right n 1000⟩

end Base
