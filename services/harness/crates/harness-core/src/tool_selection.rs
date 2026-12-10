//! Deterministic subset selection over the already admitted Tool catalog.
//! Does not grant, discover, or dispatch any Tool.
use std::{collections::HashSet, fmt};

#[derive(Clone, Debug, Eq, PartialEq)]
pub enum ToolSelectionError {
    DuplicateSelectedNames,
    OutsideAdmittedSurface(Vec<String>),
}

impl fmt::Display for ToolSelectionError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::DuplicateSelectedNames => write!(f, "Turn Tool Working Set names must be unique"),
            Self::OutsideAdmittedSurface(names) => write!(
                f,
                "Turn Tool Working Set references Tools outside the admitted surface: {:?}",
                names
            ),
        }
    }
}
impl std::error::Error for ToolSelectionError {}

/// Mirror select_turn_tool_working_set from turn_projection.py.
/// Preserve admitted catalog order; never discover or authorize new Tools.
pub fn select_tool_indices(
    admitted_names: &[&str],
    selected_names: Option<&[&str]>,
) -> Result<Vec<usize>, ToolSelectionError> {
    let Some(names) = selected_names else {
        return Ok((0..admitted_names.len()).collect());
    };
    let selected: HashSet<&str> = names.iter().copied().collect();
    if selected.len() != names.len() {
        return Err(ToolSelectionError::DuplicateSelectedNames);
    }
    let available: HashSet<&str> = admitted_names.iter().copied().collect();
    let mut missing: Vec<String> = selected
        .difference(&available)
        .map(|name| (*name).to_string())
        .collect();
    if !missing.is_empty() {
        missing.sort();
        return Err(ToolSelectionError::OutsideAdmittedSurface(missing));
    }
    Ok(admitted_names
        .iter()
        .enumerate()
        .filter_map(|(i, name)| selected.contains(name).then_some(i))
        .collect())
}

#[cfg(test)]
mod compatibility_tests {
    use super::*;

    #[test]
    fn ordered_projection_matches_finite_sequence_model() {
        let alphabet = ["a", "b", "读取", "z"];
        let mut sequences = vec![vec![]];
        let mut level = sequences.clone();
        for _ in 0..3 {
            level = level
                .iter()
                .flat_map(|prefix| {
                    alphabet.map(|name| {
                        let mut next = prefix.clone();
                        next.push(name);
                        next
                    })
                })
                .collect();
            sequences.extend(level.iter().cloned());
        }
        assert_eq!(sequences.len(), 85);
        for catalog in &sequences {
            assert_eq!(
                select_tool_indices(catalog, None),
                Ok((0..catalog.len()).collect())
            );
            for selected in &sequences {
                let expected = if selected
                    .iter()
                    .enumerate()
                    .any(|(i, n)| selected[..i].contains(n))
                {
                    Err(ToolSelectionError::DuplicateSelectedNames)
                } else {
                    let mut missing: Vec<_> = selected
                        .iter()
                        .filter(|n| !catalog.contains(n))
                        .map(|n| n.to_string())
                        .collect();
                    missing.sort();
                    if missing.is_empty() {
                        Ok((0..catalog.len())
                            .filter(|&i| selected.contains(&catalog[i]))
                            .collect())
                    } else {
                        Err(ToolSelectionError::OutsideAdmittedSurface(missing))
                    }
                };
                assert_eq!(
                    select_tool_indices(catalog, Some(selected)),
                    expected,
                    "catalog={catalog:?}, selection={selected:?}"
                );
            }
        }
    }

    #[test]
    fn error_display_preserves_diagnostic_information() {
        assert!(!ToolSelectionError::DuplicateSelectedNames
            .to_string()
            .trim()
            .is_empty());
        let diagnostic =
            ToolSelectionError::OutsideAdmittedSurface(vec!["读取".into(), "z".into()]).to_string();
        assert!(diagnostic.contains("读取") && diagnostic.contains("z"));
    }
}
