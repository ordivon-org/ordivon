//! PostgreSQL admission owner: retry.

// Only retry a server-confirmed, fully aborted SERIALIZABLE transaction.
// An uncertain COMMIT or an external process effect is never eligible.
const MAX_ABORTED_TRANSACTION_ATTEMPTS: u32 = 8;
pub(crate) fn retry_aborted_transaction<T, E>(
    mut transaction: impl FnMut() -> Result<T, E>,
    is_serialization_abort: impl Fn(&E) -> bool,
    mut wait: impl FnMut(std::time::Duration),
) -> Result<T, E> {
    for attempt in 0..MAX_ABORTED_TRANSACTION_ATTEMPTS {
        match transaction() {
            Err(ref e)
                if is_serialization_abort(e) && attempt + 1 < MAX_ABORTED_TRANSACTION_ATTEMPTS =>
            {
                // 4,8,16,32,64,64,64ms; each retry re-enters the whole transaction.
                wait(std::time::Duration::from_millis(4_u64 << attempt.min(4)));
            }
            result => return result,
        }
    }
    unreachable!("last bounded attempt must return")
}
#[cfg(test)]
mod serializable_retry_tests {
    use super::*;
    use proptest::prelude::*;

    #[derive(Clone, Copy, Debug, Eq, PartialEq)]
    enum Fault {
        Aborted,
        UnknownCommit,
        Other,
    }

    proptest! {
        #[test]
        fn recovery_model_retries_only_whole_aborted_transactions(
            aborts in 0usize..=10, acknowledged in any::<bool>(), applied in any::<bool>(),
        ) {
            // 0..aborts previously aborted transactions have no durable effects.
            // After that prefix the server either acknowledged the effect, lost
            // its acknowledgement (with or without a commit), or rejected it.
            let terminal = match (acknowledged, applied) {
                (true, true) => Ok(()),
                (true, false) => Err(Fault::Other),
                (false, _) => Err(Fault::UnknownCommit),
            };
            let mut calls = 0;
            let mut effects = 0;
            let mut waits = Vec::new();
            let result = retry_aborted_transaction(
                || {
                    calls += 1;
                    if calls <= aborts {
                        return Err(Fault::Aborted);
                    }
                    effects += usize::from(applied);
                    terminal
                },
                |err| *err == Fault::Aborted,
                |d| waits.push(d.as_millis()),
            );
            let schedule = [4, 8, 16, 32, 64, 64, 64];
            let budget = schedule.len() + 1;
            prop_assert_eq!(result, if aborts < budget { terminal } else { Err(Fault::Aborted) });
            prop_assert_eq!(calls, budget.min(aborts + 1));
            prop_assert_eq!(effects, usize::from(applied && aborts < budget));
            prop_assert_eq!(waits.as_slice(), &schedule[..schedule.len().min(aborts)]);
        }
    }
}
