---- MODULE ApMutex ----
EXTENDS Integers
VARIABLES
    \* @type: Int;
    lock,
    \* @type: Set(Int);
    crit

Init == lock = 0 /\ crit = {}
Enter(p) == lock = 0 /\ lock' = p /\ crit' = crit \cup {p}
Leave(p) == p \in crit /\ lock' = 0 /\ crit' = crit \ {p}
Next == \E p \in 1..3 : Enter(p) \/ Leave(p)
NextBroken == \E p \in 1..3 : lock' = lock /\ crit' = crit \cup {p}

MutualExclusion == \A p, q \in crit : p = q
====
