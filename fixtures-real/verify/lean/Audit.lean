import Lean
import Order.Total

open Lean in
#eval show CoreM Unit from do
  for n in [``Order.antisymmetric, ``Order.total] do
    let axs ← Lean.collectAxioms n
    IO.println s!"{n}: {axs.toList}"
