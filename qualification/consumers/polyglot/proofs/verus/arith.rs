use vstd::prelude::*;

verus! {

pub open spec fn double_spec(x: int) -> int { 2 * x }

pub fn double(x: u32) -> (r: u64)
    ensures r == double_spec(x as int),
{
    (x as u64) * 2
}

pub fn max(a: u32, b: u32) -> (r: u32)
    ensures r >= a && r >= b && (r == a || r == b),
{
    if a >= b { a } else { b }
}

} // verus!
