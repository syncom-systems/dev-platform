//! A PyO3 extension module.
use pyo3::prelude::*;

/// Sum of squares below `n`.
#[pyfunction]
fn sum_squares(n: u64) -> u64 {
    (0..n).map(|i| i * i).sum()
}

#[pymodule]
fn fastmath(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(sum_squares, m)?)
}
