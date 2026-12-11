//! Pure allocation predicate used by the PG resource transaction.
#[derive(
    Clone, Copy, Debug, PartialEq, Eq, serde::Serialize, serde::Deserialize, schemars::JsonSchema,
)]
#[serde(rename_all = "snake_case", tag = "kind", deny_unknown_fields)]
pub enum FitBlocker {
    CpuOverflow {
        used: u64,
        request: u64,
    },
    Cpu {
        used: u64,
        request: u64,
        capacity: u64,
    },
    Memory {
        request: u64,
        free: u64,
    },
    Pids {
        request: u64,
        free: u64,
    },
}

pub(crate) fn fit_decision(
    cpu_used: u64,
    cpu_request: u64,
    cpu_capacity: u64,
    memory_request: u64,
    memory_free: u64,
    pids_request: u64,
    pids_free: u64,
) -> Result<(), FitBlocker> {
    let sum = cpu_used
        .checked_add(cpu_request)
        .ok_or(FitBlocker::CpuOverflow {
            used: cpu_used,
            request: cpu_request,
        })?;
    if sum > cpu_capacity {
        return Err(FitBlocker::Cpu {
            used: cpu_used,
            request: cpu_request,
            capacity: cpu_capacity,
        });
    }
    if memory_request > memory_free {
        return Err(FitBlocker::Memory {
            request: memory_request,
            free: memory_free,
        });
    }
    if pids_request > pids_free {
        return Err(FitBlocker::Pids {
            request: pids_request,
            free: pids_free,
        });
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn fit_decision_preserves_original_predicate_and_exact_first_blocker() {
        let values = [0, 1, 2, u64::MAX - 1, u64::MAX];
        let mut counts = [0usize; 5];
        for used in values {
            for request in values {
                for cap in values {
                    for memory in values {
                        for free in values {
                            for pids in values {
                                for pfree in values {
                                    let result =
                                        fit_decision(used, request, cap, memory, free, pids, pfree);
                                    let original =
                                        used.checked_add(request).is_some_and(|sum| sum <= cap)
                                            && memory <= free
                                            && pids <= pfree;
                                    assert_eq!(result.is_ok(), original);
                                    let index = match result {
                                        Ok(()) => 0,
                                        Err(FitBlocker::CpuOverflow { .. }) => {
                                            assert!(used.checked_add(request).is_none());
                                            1
                                        }
                                        Err(FitBlocker::Cpu {
                                            used: u,
                                            request: r,
                                            capacity: c,
                                        }) => {
                                            assert_eq!((u, r, c), (used, request, cap));
                                            assert!(used.checked_add(request).unwrap() > cap);
                                            2
                                        }
                                        Err(FitBlocker::Memory {
                                            request: r,
                                            free: f,
                                        }) => {
                                            assert_eq!((r, f), (memory, free));
                                            assert!(memory > free);
                                            3
                                        }
                                        Err(FitBlocker::Pids {
                                            request: r,
                                            free: f,
                                        }) => {
                                            assert_eq!((r, f), (pids, pfree));
                                            assert!(pids > pfree);
                                            4
                                        }
                                    };
                                    counts[index] += 1;
                                }
                            }
                        }
                    }
                }
            }
        }
        assert!(counts.iter().all(|n| *n > 0));
        assert_eq!(counts.iter().sum::<usize>(), 78125);
        eprintln!("FIT_DECISION_MATRIX {:?}", counts);
    }
}
#[cfg(kani)]
mod proof {
    #[kani::proof]
    fn allocation_never_exceeds_observed_supply() {
        let used: u64 = kani::any();
        let request: u64 = kani::any();
        let cap: u64 = kani::any();
        let memory: u64 = kani::any();
        let free: u64 = kani::any();
        let pids: u64 = kani::any();
        let pfree: u64 = kani::any();
        use super::FitBlocker;
        let actual = super::fit_decision(used, request, cap, memory, free, pids, pfree);
        let sum = u128::from(used) + u128::from(request);
        let expected = if sum > u128::from(u64::MAX) {
            Err(FitBlocker::CpuOverflow { used, request })
        } else if sum > u128::from(cap) {
            Err(FitBlocker::Cpu {
                used,
                request,
                capacity: cap,
            })
        } else if memory > free {
            Err(FitBlocker::Memory {
                request: memory,
                free,
            })
        } else if pids > pfree {
            Err(FitBlocker::Pids {
                request: pids,
                free: pfree,
            })
        } else {
            Ok(())
        };
        assert_eq!(actual, expected);
        assert_eq!(
            actual.is_ok(),
            sum <= u128::from(cap) && memory <= free && pids <= pfree
        );
        kani::cover!(actual.is_ok());
        kani::cover!(matches!(actual, Err(FitBlocker::CpuOverflow { .. })));
        kani::cover!(matches!(actual, Err(FitBlocker::Cpu { .. })));
        kani::cover!(matches!(actual, Err(FitBlocker::Memory { .. })));
        kani::cover!(matches!(actual, Err(FitBlocker::Pids { .. })));
        kani::cover!(used == u64::MAX && request > 0);
    }
}
