import Lean
import Order.Total

open Lean in
#eval show CoreM Unit from do
  for n in ← IO.FS.lines "lean/names.txt" do
    unless (← getEnv).contains n.toName do throwError "{n} is not declared"
    IO.println s!"{n}: declared"
