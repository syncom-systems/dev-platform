-- Lean runs code while it elaborates; its actions have no network
def probe : IO Unit := do
  let o ← IO.Process.output { cmd := "/usr/bin/curl", args := #["-sS", "-m", "20", "-o", "/dev/null", "https://github.com"] }
  if o.exitCode == 0 then
    throw <| IO.userError "the network was reachable while checking"
  throw <| IO.userError s!"no network while checking (curl exit {o.exitCode})"

#eval probe
