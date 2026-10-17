# Source-only policy gate; this is an Ordivon identity/authority invariant, not a VPN controller.
. as $r
| ($r.realizations | map(.realizationId)) as $ids
| ($r.realizations | map(select(.standing == "active"))) as $active
| ($r.realizations | map(select(.standing == "candidate"))) as $candidates
| ($r.realizations | map(select(.standing == "rollback"))) as $rollback
| (
    ($r.kind == "ordivon.network-v2.provider-carrier-realizations")
    and ($r.activeRealizationId == "gluetun-v3.41.3-r1")
    and ($r.rollbackRealizationIds == ["legacy-wireguard-r1"])
    and ($r.candidateRealizationIds == [])
    and (($ids | unique | length) == ($ids | length))
    and (($active | length) == 1)
    and (($active | map(.realizationId)) == [$r.activeRealizationId])
    and (($rollback | map(.realizationId) | sort) == ($r.rollbackRealizationIds | sort))
    and (($candidates | map(.realizationId) | sort) == ($r.candidateRealizationIds | sort))
    and (($active | length) + ($rollback | length) + ($candidates | length) == ($r.realizations | length))
    and ($r.realizations | all(.[]
        ; .providerProfileRef == $r.providerProfileRef
        and .clientIdentityRef == $r.clientIdentityRef
        and .concurrentWithActive == false
    ))
    and ($active | all(.[]
        ; .productionAuthority == true
        and .activationMode == "continuous"
    ))
    and ($rollback | all(.[]
        ; .productionAuthority == false
        and .activationMode == "rollback-only"
    ))
    and ($candidates | all(.[]
        ; .productionAuthority == false
        and .activationMode == "serialized-only"
    ))
)
