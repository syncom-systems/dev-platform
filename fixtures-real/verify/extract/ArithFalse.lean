import Arith
open Aeneas Aeneas.Std Result

-- false: max returns its second argument when it is larger
theorem arith.max_first (a b : Std.U32) : arith.max a b = ok a := by
  unfold arith.max
  split <;> simp_all
