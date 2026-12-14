//! Narrow source compatibility for Python's existing _text guard.
//! Not a new global string or identity policy.

/// CPython str.strip includes C0 0x1c..0x1f in addition to Unicode
/// White_Space; Rust's default trim does not include those four bytes.
fn python_strip_whitespace(ch: char) -> bool {
    ch.is_whitespace() || ('\u{001c}'..='\u{001f}').contains(&ch)
}

pub fn valid_trimmed(value: &str, max_bytes: usize) -> bool {
    !value.is_empty()
        && value.len() <= max_bytes
        && value.trim_matches(python_strip_whitespace) == value
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn python_trimmed_text_contract_over_unicode_scalars() {
        // CPython 3.15.1 str.isspace() over Unicode scalars, independently
        // generated from the source language, not Rust's whitespace predicate.
        let python_space = |ch: char| matches!(ch as u32, 0x9..=0xd | 0x1c..=0x20 | 0x85 | 0xa0 | 0x1680 | 0x2000..=0x200a | 0x2028..=0x2029 | 0x202f | 0x205f | 0x3000);
        assert!(!valid_trimmed("", usize::MAX));
        let mut text = String::with_capacity(6);
        for ch in (0..=0x10ffff).filter_map(char::from_u32) {
            let expected = !python_space(ch);
            let mut bytes = [0; 4];
            let single = ch.encode_utf8(&mut bytes);
            let n = single.len();
            assert_eq!(valid_trimmed(single, n), expected, "{ch:?}");
            assert!(!valid_trimmed(single, n - 1), "{ch:?}");
            text.clear();
            text.push(ch);
            text.push('a');
            assert_eq!(valid_trimmed(&text, n + 1), expected, "{ch:?}");
            text.clear();
            text.push('a');
            text.push(ch);
            assert_eq!(valid_trimmed(&text, n + 1), expected, "{ch:?}");
            text.push('b');
            assert!(valid_trimmed(&text, n + 2), "{ch:?}");
        }
    }
}
