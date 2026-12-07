use vstd::prelude::*;

verus! {

pub fn quadruple(x: u32) -> (r: u64)
    ensures r == arith::double_spec(2 * x as int),
{
    let d = arith::double(x);
    d * 2
}

} // verus!
