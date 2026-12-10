"""System tools namespace."""

from mtp.core.docgen import namespace

namespace("aide")

# Import toolsets to trigger registration
from . import screen  # noqa: E402, F401
from . import early_exit  # noqa: E402, F401
