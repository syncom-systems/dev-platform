import Base.Amount

namespace Use

def total (a b : Base.Amount) : Nat := a.units + b.units

theorem total_bounded (a b : Base.Amount) : total a b ≤ 2000 := by
  have := a.bounded
  have := b.bounded
  unfold total
  omega

theorem total_bounded.witness : ∃ (_ : Base.Amount), ∃ (_ : Base.Amount), True :=
  ⟨.capped 0, .capped 0, trivial⟩

end Use
