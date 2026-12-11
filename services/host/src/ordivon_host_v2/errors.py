class HostV2Error(RuntimeError):
    pass


class InvalidArgumentError(ValueError):
    """Caller-supplied argument violates an explicit Host domain boundary."""


class ConflictError(HostV2Error):
    pass


class WorkSnapshotPreconditionFailed(ConflictError):
    """This exact proposal did not pass the locked Host head; no foreign-effect claim."""

    def __init__(
        self, work_ref: str, expected: int, observed: int, state: str, request_digest: str
    ) -> None:
        self.work_ref = work_ref
        self.expected_revision = expected
        self.current_revision = observed
        self.work_state = state
        self.request_digest = request_digest
        if state != "open":
            self.reason = "work_terminal"
        elif expected > observed:
            self.reason = "expected_revision_ahead"
        else:
            self.reason = "expected_revision_stale"
        detail = (
            f"expected revision {expected}, current revision is {observed}"
            if expected != observed else "terminal work cannot be checkpointed or reopened"
        )
        super().__init__(detail)


class WorkRevisionUnavailable(ConflictError):
    """Observed missing revision refined by the Work row in the same transaction.

    Never assert a historical retention policy, future commit or external effect.
    """

    def __init__(self, work_ref: str, requested_revision: int, current_revision: int) -> None:
        self.work_ref = work_ref
        self.requested_revision = requested_revision
        self.current_revision = current_revision
        if requested_revision > current_revision:
            self.reason = "revision_ahead_of_current"
        elif requested_revision < current_revision:
            self.reason = "historical_snapshot_absent"
        else:
            self.reason = "current_snapshot_missing"
        super().__init__(f"work {work_ref} has no revision {requested_revision}")


class WorkNotFound(RuntimeError):
    pass


class ActorRefNotFound(RuntimeError):
    pass
