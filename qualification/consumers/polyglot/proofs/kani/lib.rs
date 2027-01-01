//! Kani proofs of `order`.

mod order;
use order::{before, Envelope};

#[cfg(kani)]
fn any_envelope() -> Envelope {
    Envelope { prio: kani::any(), seq: kani::any() }
}

#[cfg(kani)]
#[kani::proof]
fn antisymmetric() {
    let (a, b) = (any_envelope(), any_envelope());
    assert!(!(before(a, b) && before(b, a)));
}

#[cfg(kani)]
#[kani::proof]
fn total() {
    let (a, b) = (any_envelope(), any_envelope());
    kani::assume(a.prio != b.prio || a.seq != b.seq);
    assert!(before(a, b) || before(b, a));
    kani::cover!(a.prio == b.prio);
}
