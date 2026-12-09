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
    fn all_tools_when_no_selection() {
        assert_eq!(select_tool_indices(&["a", "b"], None), Ok(vec![0, 1]));
    }
    #[test]
    fn explicitly_empty_selection() {
        assert_eq!(select_tool_indices(&["a"], Some(&[])), Ok(vec![]));
    }
    #[test]
    fn selected_tools_preserve_admitted_order() {
        assert_eq!(
            select_tool_indices(&["a", "b", "c"], Some(&["c", "a"])),
            Ok(vec![0, 2])
        );
    }
    #[test]
    fn repeated_selected_tool_is_rejected() {
        assert_eq!(
            select_tool_indices(&["read"], Some(&["read", "read"])),
            Err(ToolSelectionError::DuplicateSelectedNames)
        );
    }
    #[test]
    fn missing_tools_are_sorted_and_rejected() {
        assert_eq!(
            select_tool_indices(&["read"], Some(&["z", "write"])),
            Err(ToolSelectionError::OutsideAdmittedSurface(vec![
                "write".into(),
                "z".into()
            ]))
        );
    }
    #[test]
    fn unicode_tool_name_is_exact() {
        assert_eq!(
            select_tool_indices(&["读取", "write"], Some(&["读取"])),
            Ok(vec![0])
        );
    }
}
