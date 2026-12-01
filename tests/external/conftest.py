import sys
from pathlib import Path

# The save tests' FakeServer (tests/saves/fakes.py) is imported by name, as in the tests next to it.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "saves"))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
