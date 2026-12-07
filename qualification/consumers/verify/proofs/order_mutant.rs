//! A total order on envelopes.

/// An envelope: a priority and a sequence number.
#[derive(Clone, Copy)]
pub struct Envelope {
    pub prio: u8,
    pub seq: u32,
}

/// Higher priority first, then older first.
pub fn before(a: Envelope, b: Envelope) -> bool {
    a.prio > b.prio || (a.prio == b.prio && a.seq <= b.seq)
}
