#!/usr/bin/env python3
"""Fast local test subset (<60s): unit/board/monitor + review regressions.

Full contract suite (subprocess/fsync heavy) still: python -m unittest discover -s tests -v
"""
import pathlib
import sys
import unittest

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

MODULES = [
    "test_unit",
    "test_board",
    "test_monitor",
    "test_review_core",
    "test_review_state",
    "test_review_hardening",
    "test_review_flow",
    "test_review_delivery",
]


def main() -> int:
    loader = unittest.TestLoader()
    suite = unittest.TestSuite()
    loaded = []
    for name in MODULES:
        try:
            suite.addTests(loader.loadTestsFromName(name))
            loaded.append(name)
        except Exception as exc:  # module may not exist yet; keep fast suite usable
            print("skip %s: %s" % (name, exc))
    print("fast subset:", ", ".join(loaded))
    result = unittest.TextTestRunner(verbosity=1).run(suite)
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main())
