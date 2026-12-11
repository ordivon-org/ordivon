//! Source protocol extensions. Validation of an action proposal is not
//! authorization to apply it to WorkingSet or dispatch a Tool.
mod tool_program;
mod working_view;
pub(super) use tool_program::program_action;
pub(super) use working_view::{promotion, request_extensions, transition};
