from pathlib import Path
import sys

# Standalone source scripts do not require a wheel or a global PYTHONPATH.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
try:
    from ordivon_harness.runtime_reattachment import (
        LossMode as LossMode,
        ReattachmentError as ReattachmentError,
        RuntimeClient as RuntimeClient,
        SubmissionRef as SubmissionRef,
        original as original,
        submit_once as submit_once,
    )
finally:
    sys.path.pop(0)
