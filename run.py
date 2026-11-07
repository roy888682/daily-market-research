"""Run the report without installing the local package."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))
from market_report.runner import main

if __name__ == "__main__":
    raise SystemExit(main())
