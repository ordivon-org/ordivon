//! Model -> Tool Call boundary of the existing Python AgentToolCall contract.
//!
//! This projection validates *what the model proposed*, not permission to
//! perform the physical operation. A complete Run Contract, PG lease/fence,
//! Tool Step Intent and owner receipt are separate, currently unproven gates.
use std::collections::HashSet;

use ordivon_harness_core::CanonicalDocument;

use crate::tool_surface::{DomainToolSurface, ToolSurfaceError};

pub use ordivon_harness_core::source_tool_call::{
    inspect_model_tool_call, ModelToolCall, ToolCallDecodeError,
};

/// Pure standing only: never grants a Runtime/Provider dispatch.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum ModelToolCallStanding {
    DuplicateCallIdentity,
    LocallyRejectedProviderArguments,
    NotOnVisibleGrantedToolSurface,
    /// STILL NOT authorized: must validate the full Run Contract and durable
    /// Store/Lease/Fence before Runtime or Domain-owned Tool execution.
    NeedsAuthenticatedContractAndDurableAdmission,
}

/// Source order: Python ordivon/loop.py processes duplicate identities
/// BEFORE argument errors, then domain_tools._GrantedDomainToolBridge checks
/// admitted names before forwarding an executable call. No seen-set mutation
/// occurs in this pure function; the actual Loop must journal and own it.
pub fn preflight_domain_model_call(
    surface: &DomainToolSurface,
    catalog: &CanonicalDocument,
    contract_catalog_digest: &str,
    contract_grant_digest: &str,
    proposed: &ModelToolCall,
    prior_call_ids: &HashSet<String>,
) -> Result<ModelToolCallStanding, ToolSurfaceError> {
    surface.require_contract_binding(contract_catalog_digest, contract_grant_digest)?;
    surface.model_definitions(catalog)?;
    if prior_call_ids.contains(proposed.tool_call_id()) {
        return Ok(ModelToolCallStanding::DuplicateCallIdentity);
    }
    if proposed.argument_error().is_some() {
        return Ok(ModelToolCallStanding::LocallyRejectedProviderArguments);
    }
    if !surface
        .ordered_names()
        .iter()
        .any(|name| name == proposed.name())
    {
        return Ok(ModelToolCallStanding::NotOnVisibleGrantedToolSurface);
    }
    Ok(ModelToolCallStanding::NeedsAuthenticatedContractAndDurableAdmission)
}

#[cfg(test)]
mod tests {
    use super::*;
    use ordivon_harness_core::loads_strict;

    #[test]
    fn all_null_diagnostics_are_normalized_away() {
        let a = loads_strict(r#"{"toolCallId":"call:1","name":"tool","arguments":{}}"#).unwrap();
        let b = loads_strict(r#"{"toolCallId":"call:1","name":"tool","arguments":{},"providerArguments":{"error":null,"rawDigest":null,"preview":null}}"#).unwrap();
        assert_eq!(
            inspect_model_tool_call(&a).unwrap().digest(),
            inspect_model_tool_call(&b).unwrap().digest()
        );
    }

    #[test]
    fn partial_provider_diagnostics_fail_closed() {
        let x = loads_strict(r#"{"toolCallId":"call:1","name":"tool","arguments":{},"providerArguments":{"error":"broken","rawDigest":null,"preview":null}}"#).unwrap();
        assert_eq!(
            inspect_model_tool_call(&x),
            Err(ToolCallDecodeError::InvalidModelToolCall)
        );
    }

    #[test]
    fn untrusted_model_call_cannot_become_execution_authority() {
        let catalog = loads_strict(r#"{"schemaVersion":1,"kind":"ordivon.domain-tool-catalog","domainId":"domain:lab","revision":"r1","tools":[{"name":"read","description":"Read file","inputSchema":{}},{"name":"edit","description":"Edit file","inputSchema":{}}]}"#).unwrap();
        let surface =
            crate::tool_surface::project_domain_tool_surface(&catalog, &["read"]).unwrap();
        let call = inspect_model_tool_call(
            &loads_strict(r#"{"toolCallId":"call:1","name":"read","arguments":{}}"#).unwrap(),
        )
        .unwrap();
        let standing = preflight_domain_model_call(
            &surface,
            &catalog,
            surface.catalog_digest(),
            surface.grant_digest(),
            &call,
            &HashSet::new(),
        )
        .unwrap();
        assert_eq!(
            standing,
            ModelToolCallStanding::NeedsAuthenticatedContractAndDurableAdmission
        );
        assert_eq!(
            preflight_domain_model_call(
                &surface,
                &catalog,
                "sha256:forged",
                surface.grant_digest(),
                &call,
                &HashSet::new()
            ),
            Err(ToolSurfaceError::BindingMismatch)
        );
    }
}
