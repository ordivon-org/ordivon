//! Narrow source compatibility for Python's existing _text guard.
//! Not a new global string or identity policy.

pub(crate) use ordivon_harness_core::source_text::valid_trimmed;

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn python_control_whitespace_is_not_a_valid_identity() {
        for c in '\u{001c}'..='\u{001f}' {
            assert!(!valid_trimmed(&format!("{c}agent"), 300));
        }
        assert!(valid_trimmed("\u{200b}agent", 300));
    }
}
