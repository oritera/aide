"""Deprecated checkpoint resume compatibility model.

Use ``intent_core.models.checkpoint.Checkpoint`` with ``resume_decision`` for
new code. This module remains for callers that still import ``CheckpointResume``
or pass the legacy ``decision`` field.
"""

from intent_core.models.checkpoint import Checkpoint as CheckpointResume
from intent_core.models.checkpoint import CheckpointResumeDecision

__all__ = ["CheckpointResume", "CheckpointResumeDecision"]
