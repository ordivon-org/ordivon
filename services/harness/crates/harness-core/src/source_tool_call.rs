//! Original Python AgentToolCall wire validation and canonical normalization.
//! No Grant, SQL, Tool effect or transport.
use crate::{canonical_bytes, digest_bytes, CanonicalDocument, CanonicalRef};
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum ToolCallDecodeError {
    InvalidModelToolCall,
    CanonicalConstruction,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct ModelToolCall {
    tool_call_id: String,
    name: String,
    /// Python AgentToolCall.to_dict canonical SHA256, including the rule that
    /// all-null providerArguments is omitted from normalized output.
    digest: String,
    argument_error: Option<String>,
}

impl ModelToolCall {
    pub fn tool_call_id(&self) -> &str {
        &self.tool_call_id
    }

    pub fn name(&self) -> &str {
        &self.name
    }

    pub fn digest(&self) -> &str {
        &self.digest
    }

    pub fn argument_error(&self) -> Option<&str> {
        self.argument_error.as_deref()
    }
}

fn expect_string<'a>(
    document: CanonicalRef<'a>,
    key: &str,
    max_bytes: usize,
) -> Result<&'a str, ToolCallDecodeError> {
    let value = document
        .field(key)
        .and_then(CanonicalRef::as_str)
        .ok_or(ToolCallDecodeError::InvalidModelToolCall)?;
    if !crate::source_text::valid_trimmed(value, max_bytes) {
        return Err(ToolCallDecodeError::InvalidModelToolCall);
    }
    Ok(value)
}

fn valid_digest(value: &str) -> bool {
    value.len() == 71
        && value.starts_with("sha256:")
        && value[7..]
            .bytes()
            .all(|byte| byte.is_ascii_digit() || (b'a'..=b'f').contains(&byte))
}

/// Exact type/field validation of Python AgentToolCall.from_dict and
/// its to_dict canonical identity. Requires A's strict sealed representation;
/// no tool inputSchema execution validation is inferred from this parsing.
/// None is an unchanged canonical subtree; Some holds only a normalized replacement.
pub fn normalize_model_tool_call(
    value: CanonicalRef<'_>,
) -> Result<(ModelToolCall, Option<CanonicalDocument>), ToolCallDecodeError> {
    let field_count = value
        .object_len()
        .ok_or(ToolCallDecodeError::InvalidModelToolCall)?;
    let has_provider_arguments = value.field("providerArguments").is_some();
    if field_count != (if has_provider_arguments { 4 } else { 3 })
        || value.field("toolCallId").is_none()
        || value.field("name").is_none()
        || value
            .field("arguments")
            .and_then(CanonicalRef::object_len)
            .is_none()
    {
        return Err(ToolCallDecodeError::InvalidModelToolCall);
    }
    let id = expect_string(value, "toolCallId", 300)?;
    let name = expect_string(value, "name", 120)?;
    let mut argument_error = None;

    if has_provider_arguments {
        let args = value
            .field("providerArguments")
            .ok_or(ToolCallDecodeError::InvalidModelToolCall)?;
        if args.object_len() != Some(3)
            || args.field("error").is_none()
            || args.field("rawDigest").is_none()
            || args.field("preview").is_none()
        {
            return Err(ToolCallDecodeError::InvalidModelToolCall);
        }
        let all_null = ["error", "rawDigest", "preview"]
            .iter()
            .all(|key| args.field(key).is_some_and(CanonicalRef::is_null));
        if !all_null {
            let error = expect_string(args, "error", 300)?;
            let digest = args
                .field("rawDigest")
                .and_then(CanonicalRef::as_str)
                .ok_or(ToolCallDecodeError::InvalidModelToolCall)?;
            let preview = args
                .field("preview")
                .and_then(CanonicalRef::as_str)
                .ok_or(ToolCallDecodeError::InvalidModelToolCall)?;
            if !valid_digest(digest) || preview.len() > 2048 {
                return Err(ToolCallDecodeError::InvalidModelToolCall);
            }
            argument_error = Some(error.to_owned());
        }
    }

    // Python keeps an all-null providerArguments dictionary on input but
    // drops it from to_dict/digest; don't mistake input bytes for call identity.
    let normalized = if has_provider_arguments && argument_error.is_none() {
        Some(
            CanonicalDocument::object(vec![
                ("toolCallId".to_owned(), CanonicalDocument::string(id)),
                ("name".to_owned(), CanonicalDocument::string(name)),
                (
                    "arguments".to_owned(),
                    value
                        .field("arguments")
                        .ok_or(ToolCallDecodeError::InvalidModelToolCall)?
                        .to_document(),
                ),
            ])
            .map_err(|_| ToolCallDecodeError::CanonicalConstruction)?,
        )
    } else {
        None
    };
    let digest = digest_bytes(
        &normalized
            .as_ref()
            .map_or_else(|| value.canonical_bytes(), canonical_bytes),
    );
    Ok((
        ModelToolCall {
            tool_call_id: id.to_owned(),
            name: name.to_owned(),
            digest,
            argument_error,
        },
        normalized,
    ))
}

/// Read-only semantic identity; no Tool grant or execution authority.
pub fn inspect_model_tool_call(
    value: &CanonicalDocument,
) -> Result<ModelToolCall, ToolCallDecodeError> {
    normalize_model_tool_call(value.as_borrowed()).map(|(model, _)| model)
}
