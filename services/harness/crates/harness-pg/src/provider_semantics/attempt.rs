//! Additional conservative producer-transition refinement over a qualified
//! Event. The legacy terminal scanner checks record shape and current status;
//! we additionally bind same-identity predecessor, attempt and accounting.
//! This is not retry/dispatch authorization.
use super::{
    content::StateWitness,
    event::Index,
    wire::{cmp_natural, natural_successor},
    ContentWitness, ProviderRecordHead, ProviderStatus,
};
use crate::{Readback, RunEvent};
use ordivon_harness_core::CanonicalRef;

pub(super) struct Attempt<'a> {
    pub(super) head: ProviderRecordHead,
    record: CanonicalRef<'a>,
    event: &'a RunEvent,
    state: &'a StateWitness,
    failure_safety: Option<&'a str>,
}
impl<'a> Attempt<'a> {
    pub(super) fn new(
        read: &'a Readback,
        index: &Index<'a>,
        event: &'a RunEvent,
        head: ProviderRecordHead,
    ) -> Option<Self> {
        let record = index.record(event)?;
        let state_digest = record.field("stateObjectDigest")?.as_str()?;
        let ContentWitness::State(state) = read
            .provider_content_witnesses
            .get(state_digest)?
            .as_ref()?
        else {
            return None;
        };
        Some(Self {
            head,
            record,
            event,
            state,
            failure_safety: index.failure_safety(event),
        })
    }
    fn field(&self, key: &str) -> Option<&str> {
        self.record.field(key)?.as_str()
    }
    fn time(&self, key: &str) -> Option<&str> {
        self.record.field(key)?.integer_text()
    }
    fn same_input(&self, prior: &Self) -> bool {
        // Per-event qualification has already checked Run binding, adapter,
        // requested model and all content objects. These commitments must
        // also remain identical across the SAME ProviderCall identity.
        self.head.turn_id == prior.head.turn_id
            && self.head.turn_sequence == prior.head.turn_sequence
            && self.head.request_digest == prior.head.request_digest
            && self.head.provider_request_digest == prior.head.provider_request_digest
            && [
                "sourceKind",
                "sourceDigest",
                "sourceObjectDigest",
                "requestObjectDigest",
            ]
            .into_iter()
            .all(|key| self.field(key) == prior.field(key))
    }
    pub(super) fn initial(&self) -> bool {
        self.head.status == ProviderStatus::Claimed
            && self.head.claim_generation.as_str() == "1"
            && self.event.event_kind == "harness.provider-call-claimed"
    }
    pub(super) fn successor(&self, prior: &Self) -> Option<()> {
        if self.head.previous_record_digest.as_deref() != Some(prior.head.canonical_digest.as_str())
            || self.event.caused_by_event_id.as_deref() != Some(prior.event.event_id.as_str())
            || self.event.recorded_at_ms < prior.event.recorded_at_ms
            || !self.same_input(prior)
        {
            return None;
        }
        if self.head.status == ProviderStatus::Claimed {
            if self.event.event_kind != "harness.provider-call-superseded"
                || !natural_successor(
                    prior.head.claim_generation.as_str(),
                    self.head.claim_generation.as_str(),
                )
            {
                return None;
            }
            match prior.head.status {
                ProviderStatus::Claimed => {
                    if self.field("holderId") == prior.field("holderId")
                        || !cmp_natural(self.time("issuedAtMs")?, prior.time("expiresAtMs")?)
                            .is_gt()
                    {
                        return None;
                    }
                    self.state.settlement_from(prior.state, false)
                }
                ProviderStatus::Failed if prior.failure_safety == Some("pre_dispatch_safe") => {
                    self.state.settlement_from(prior.state, true)
                }
                _ => None,
            }
        } else {
            if self.head.claim_generation != prior.head.claim_generation
                || self.field("holderId") != prior.field("holderId")
                || self.time("issuedAtMs") != prior.time("issuedAtMs")
                || self.time("expiresAtMs") != prior.time("expiresAtMs")
            {
                return None;
            }
            let valid = match self.head.status {
                ProviderStatus::Dispatching => prior.head.status == ProviderStatus::Claimed,
                ProviderStatus::Failed => {
                    prior.head.status == ProviderStatus::Dispatching
                        || (prior.head.status == ProviderStatus::Claimed
                            && self.failure_safety == Some("pre_dispatch_safe"))
                }
                ProviderStatus::Completed | ProviderStatus::Unknown => {
                    prior.head.status == ProviderStatus::Dispatching
                }
                ProviderStatus::Claimed => false,
            };
            if !valid {
                return None;
            }
            self.state.settlement_from(prior.state, false)
        }
    }
}
