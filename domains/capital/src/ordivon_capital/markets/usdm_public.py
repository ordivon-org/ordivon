"""Public observation scope is independent of broker admission."""

from pathlib import Path

SYMBOLS = frozenset({"QQQUSDT", "SPYUSDT", "UVXYUSDT"})
BINDING = Path("/etc/ordivon-capital-paper/public-binding.json")
DISK_RESERVE = 16 << 30
