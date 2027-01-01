use vstd::prelude::*;

verus! {

// the postcondition is false for a == b + 1 .. : Verus must reject it
pub fn max(a: u32, b: u32) -> (r: u32)
    ensures r == a,
{
    if a >= b { a } else { b }
}

} // verus!
