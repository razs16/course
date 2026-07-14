import sys
from pathlib import Path

# study_agent.py lives one directory up from tests/ and isn't a package,
# so pytest's default import-mode won't put it on sys.path on its own.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
