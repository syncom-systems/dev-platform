---- MODULE Mutex ----
EXTENDS Naturals
CONSTANTS N
VARIABLES lock, crit

Procs == 1..N

Init == lock = 0 /\ crit = {}

Enter(p) == lock = 0 /\ lock' = p /\ crit' = crit \cup {p}
Leave(p) == p \in crit /\ lock' = 0 /\ crit' = crit \ {p}

Next == \E p \in Procs : Enter(p) \/ Leave(p)

MutualExclusion == \A p, q \in crit : p = q
====
