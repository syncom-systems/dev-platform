---- MODULE BrokenMutex ----
EXTENDS Naturals
VARIABLES crit

\* the lock check is missing: two processes can enter
Init == crit = {}
Next == \E p \in 1..3 : crit' = crit \cup {p}

MutualExclusion == \A p, q \in crit : p = q
====
