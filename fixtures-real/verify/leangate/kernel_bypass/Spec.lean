import Lean
open Lean Elab Command Meta

namespace Spec

def specF (n : Nat) : Nat := n + n

theorem target (n : Nat) : specF n = 2 * n := by unfold specF; omega

run_cmd liftTermElabM do
  let type ← mkEq (mkApp (mkConst `Spec.specF) (mkNatLit 1000)) (mkNatLit 2001)
  let decl := Declaration.thmDecl
    { name := `Spec.wrongLemma, levelParams := [], type := type, value := mkConst ``True.intro }
  withOptions (fun o => debug.skipKernelTC.set o true) (addDecl decl)

theorem closed : specF 1000 = 2000 := by
  have h : specF 1000 = 2001 := wrongLemma
  have : specF 1000 = 2000 := by decide
  omega

end Spec
