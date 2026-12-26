namespace Spec

def specF (n : Nat) : Nat := n + n

theorem target (n : Nat) : specF n = 2 * n := by unfold specF; omega

theorem closed : specF 1000 = 2000 := by decide

inductive Verdict (Reason : Type) where
  | allowed
  | refused (reason : Reason)

def admit (limit : Nat) (n : Nat) : Verdict Nat := if n ≤ limit then .allowed else .refused (n - limit)

theorem admit.reaches_allowed : ∃ (limit n : Nat), admit limit n = .allowed := ⟨0, 0, rfl⟩

theorem admit.reaches_refused : ∃ (limit n reason : Nat), admit limit n = .refused reason := ⟨0, 1, 1, rfl⟩

def first {α : Type u} (xs : List α) : Option α := xs.head?

theorem first.reaches_none : ∃ (α : Type) (xs : List α), first xs = none := ⟨Nat, [], rfl⟩

theorem first.reaches_some : ∃ (α : Type) (xs : List α) (value : α), first xs = some value := ⟨Nat, [1], 1, rfl⟩

def Small (n : Nat) : Prop := n ≤ 10

theorem Small.holds_somewhere : ∃ (n : Nat), Small n := ⟨10, Nat.le_refl 10⟩

theorem Small.fails_somewhere : ∃ (n : Nat), ¬ Small n := ⟨11, by unfold Small; omega⟩

inductive Doubles : Nat → Nat → Prop where
  | double (n : Nat) : Doubles n (specF n)

theorem Doubles.determinate (n a b : Nat) (first : Doubles n a) (second : Doubles n b) : a = b := by
  cases first; cases second; rfl

theorem Doubles.total (n : Nat) : ∃ o, Doubles n o := ⟨specF n, .double n⟩

theorem Doubles.related_somewhere : ∃ (n o : Nat), Doubles n o := ⟨0, specF 0, .double 0⟩

def Halves (n half : Nat) : Prop := n = specF half

theorem Halves.determinate (n a b : Nat) (first : Halves n a) (second : Halves n b) : a = b := by
  unfold Halves specF at *; omega

theorem Halves.related_somewhere : ∃ (n half : Nat), Halves n half := ⟨0, 0, rfl⟩

def Near (n m : Nat) : Prop := m = n ∨ m = n + 1

theorem Near.total (n : Nat) : ∃ m, Near n m := ⟨n, .inl rfl⟩

theorem Near.related_somewhere : ∃ (n m : Nat), Near n m := ⟨0, 0, .inl rfl⟩

end Spec
