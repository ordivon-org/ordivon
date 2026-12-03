use super::super::is_digest;
use super::super::wire::*;
use ordivon_harness_core::{canonical_bytes, digest_bytes, CanonicalDocument as Doc};
/// Full original HarnessRunState v1/v2/v3 (not delta state). All retained
/// digests, exact shape, identities and collections are checked; no body kept.
pub(super) fn state(value: &Doc, run: &str) -> Check<StateWitness> {
    let v = value.as_borrowed();
    let ver = f(v, "schemaVersion")?.integer_text()?;
    let mut keys = vec![
        "schemaVersion",
        "kind",
        "harnessRunId",
        "messages",
        "observations",
        "remainingBudget",
        "requestedModelId",
        "effectiveModelId",
    ];
    let legacy = ver == "1" && v.object_len() == Some(keys.len());
    if !legacy {
        keys.extend([
            "seenModelCallIds",
            "seenToolCallIds",
            "providerUsage",
            "effectiveModelIds",
        ]);
    }
    match ver {
        "1" => (),
        "2" => keys.push("activeElapsedMs"),
        "3" => keys.extend(["activeElapsedMs", "messagesDigest", "observationDigests"]),
        _ => return None,
    }
    exact(v, &keys)?;
    if f(v, "kind")?.as_str() != Some("ordivon.harness-run-state")
        || f(v, "harnessRunId")?.as_str() != Some(run)
    {
        return None;
    }
    f(v, "remainingBudget")?.object_len()?;
    text(v, "requestedModelId", usize::MAX)?;
    model(v, "effectiveModelId")?;
    if let Some(elapsed) = f(v, "activeElapsedMs") {
        if !elapsed.is_null() && elapsed.integer_text().is_none_or(|s| s.starts_with('-')) {
            return None;
        }
    }
    if !legacy {
        for key in ["seenModelCallIds", "seenToolCallIds", "effectiveModelIds"] {
            unique_text(f(v, key)?, usize::MAX)?;
        }
        objects(f(v, "providerUsage")?)?;
    }
    let messages = f(v, "messages")?;
    let obs = f(v, "observations")?;
    if ver == "3" {
        let messages_digest = sha(v, "messagesDigest")?;
        let observation_digests = f(v, "observationDigests")?;
        items(observation_digests, |x| x.as_str().is_some_and(is_digest))?;
        if !messages.is_null() {
            objects(messages)?;
            if hash(messages) != messages_digest {
                return None;
            }
        }
        if !obs.is_null() {
            objects(obs)?;
            if obs.array_len() != observation_digests.array_len() {
                return None;
            }
            for i in 0..obs.array_len()? {
                if observation_digests.index(i)?.as_str() != Some(hash(obs.index(i)?).as_str()) {
                    return None;
                }
            }
        }
    } else {
        objects(messages)?;
        objects(obs)?;
    }
    // The transition comparator sees only canonical commitments and
    // integer counters. It never exports private messages/observations/budget
    // values, and v1/v2/v3 retention variants share a normalized identity.
    let message_digest = if messages.is_null() {
        sha(v, "messagesDigest")?.to_owned()
    } else {
        hash(messages)
    };
    let observation_digests = if obs.is_null() {
        value.get("observationDigests")?
    } else {
        Doc::array(
            (0..obs.array_len()?)
                .map(|i| Some(Doc::string(hash(obs.index(i)?))))
                .collect::<Option<Vec<_>>>()?,
        )
        .ok()?
    };
    let mut fixed = vec![
        ("messagesDigest".to_owned(), Doc::string(message_digest)),
        ("observationDigests".to_owned(), observation_digests),
    ];
    for key in [
        "requestedModelId",
        "effectiveModelId",
        "seenModelCallIds",
        "seenToolCallIds",
        "providerUsage",
        "effectiveModelIds",
    ] {
        fixed.push((
            key.to_owned(),
            if let Some(value) = value.get(key) {
                value
            } else {
                Doc::array(vec![]).ok()?
            },
        ));
    }
    let budget = f(v, "remainingBudget")?;
    let budget_other = Doc::object(
        budget
            .object_entries()?
            .filter(|(key, _)| !matches!(*key, "wallTimeMs" | "modelRetries"))
            .map(|(key, value)| (key.to_owned(), value.to_document()))
            .collect(),
    )
    .ok()?;
    let retries = f(budget, "modelRetries");
    Some(StateWitness {
        fixed_digest: digest_bytes(&canonical_bytes(&Doc::object(fixed).ok()?)),
        other_budget_digest: digest_bytes(&canonical_bytes(&budget_other)),
        retry_digest: retries.map(hash),
        retry_natural: retries.and_then(natural).map(str::to_owned),
        wall_time: f(budget, "wallTimeMs")
            .and_then(|v| v.integer_text())
            .map(str::to_owned),
        elapsed: f(v, "activeElapsedMs").and_then(natural).map(str::to_owned),
    })
}
/// Immutable source-state commitments used by attempt refinement. This
/// projection carries no model messages, tool observations or budget values
/// other than the two accounting counters and active elapsed time.
#[derive(Clone, Debug)]
pub(crate) struct StateWitness {
    fixed_digest: String,
    other_budget_digest: String,
    retry_digest: Option<String>,
    retry_natural: Option<String>,
    wall_time: Option<String>,
    elapsed: Option<String>,
}
impl StateWitness {
    pub(in crate::provider_semantics) fn settlement_from(
        &self,
        prior: &Self,
        consume_retry: bool,
    ) -> Check<()> {
        if self.fixed_digest != prior.fixed_digest
            || self.other_budget_digest != prior.other_budget_digest
        {
            return None;
        }
        if consume_retry {
            if !natural_successor(
                self.retry_natural.as_deref()?,
                prior.retry_natural.as_deref()?,
            ) {
                return None;
            }
        } else if self.retry_digest != prior.retry_digest {
            return None;
        }
        if cmp_integer(self.wall_time.as_deref()?, prior.wall_time.as_deref()?).is_gt() {
            return None;
        }
        if let Some(previous) = prior.elapsed.as_deref() {
            if cmp_natural(self.elapsed.as_deref()?, previous).is_lt() {
                return None;
            }
        }
        Some(())
    }
}
