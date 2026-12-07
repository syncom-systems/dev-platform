use serde::Serialize;

#[derive(Serialize, Clone, Copy)]
pub struct Cents(pub u32);

pub fn add(a: Cents, b: Cents) -> Option<Cents> {
    match a.0.checked_add(b.0) {
        Some(c) => Some(Cents(c)),
        None => None,
    }
}
