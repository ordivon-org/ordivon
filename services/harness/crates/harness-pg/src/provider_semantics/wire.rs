//! Validate private source documents while their original bytes are in scope.
//! Only metadata witnesses leave this module; unsupported shapes never qualify.
use super::is_digest;
use ordivon_harness_core::source_text::valid_trimmed;
use ordivon_harness_core::{digest_bytes, CanonicalRef as Ref};
use std::collections::BTreeSet;

pub(in crate::provider_semantics) type Check<T> = Option<T>;
pub(in crate::provider_semantics) fn f<'a>(v: Ref<'a>, k: &str) -> Check<Ref<'a>> {
    v.field(k)
}
pub(in crate::provider_semantics) fn text<'a>(v: Ref<'a>, k: &str, max: usize) -> Check<&'a str> {
    f(v, k)?.as_str().filter(|s| valid_trimmed(s, max))
}
pub(in crate::provider_semantics) fn sha<'a>(v: Ref<'a>, k: &str) -> Check<&'a str> {
    f(v, k)?.as_str().filter(|s| is_digest(s))
}
pub(in crate::provider_semantics) fn exact(v: Ref<'_>, keys: &[&str]) -> Check<()> {
    (v.object_len() == Some(keys.len()) && keys.iter().all(|k| v.field(k).is_some())).then_some(())
}
pub(in crate::provider_semantics) fn items(v: Ref<'_>, p: impl Fn(Ref<'_>) -> bool) -> Check<()> {
    (0..v.array_len()?)
        .all(|i| v.index(i).is_some_and(&p))
        .then_some(())
}
pub(in crate::provider_semantics) fn unique_text(v: Ref<'_>, max: usize) -> Check<()> {
    let mut seen = BTreeSet::new();
    for i in 0..v.array_len()? {
        let s = v.index(i)?.as_str()?;
        if !valid_trimmed(s, max) || !seen.insert(s) {
            return None;
        }
    }
    Some(())
}
pub(in crate::provider_semantics) fn objects(v: Ref<'_>) -> Check<()> {
    items(v, |x| x.object_len().is_some())
}
pub(in crate::provider_semantics) fn model(v: Ref<'_>, key: &str) -> Check<()> {
    let value = f(v, key)?;
    if !value.is_null() {
        text(v, key, usize::MAX)?;
    }
    Some(())
}
pub(in crate::provider_semantics) fn hash(v: Ref<'_>) -> String {
    digest_bytes(&v.canonical_bytes())
}

pub(in crate::provider_semantics) fn natural(v: Ref<'_>) -> Check<&str> {
    v.integer_text().filter(|s| !s.starts_with('-'))
}
pub(in crate::provider_semantics) fn cmp_natural(a: &str, b: &str) -> std::cmp::Ordering {
    a.len().cmp(&b.len()).then_with(|| a.cmp(b))
}

/// Canonical decimal strings, not machine-word conversion.
pub(in crate::provider_semantics) fn cmp_integer(a: &str, b: &str) -> std::cmp::Ordering {
    match (a.strip_prefix('-'), b.strip_prefix('-')) {
        (Some(a), Some(b)) => cmp_natural(b, a),
        (Some(_), None) => std::cmp::Ordering::Less,
        (None, Some(_)) => std::cmp::Ordering::Greater,
        (None, None) => cmp_natural(a, b),
    }
}
pub(in crate::provider_semantics) fn natural_successor(prior: &str, next: &str) -> bool {
    let mut digits = prior.as_bytes().to_vec();
    for digit in digits.iter_mut().rev() {
        if *digit == b'9' {
            *digit = b'0';
        } else {
            *digit += 1;
            return digits == next.as_bytes();
        }
    }
    // All prior digits were nine; exact successor has a new leading one.
    next.as_bytes().first() == Some(&b'1') && next.as_bytes().get(1..) == Some(digits.as_slice())
}
