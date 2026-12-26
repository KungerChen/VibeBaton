"""Enable default unittest discovery and handle explicitly enumerated modules."""
import sys

# Explicit module lists do not visit load_tests in child packages.
if (__name__ == "tests" and len(sys.argv) > 1 and sys.argv[1].lower() != "discover"
        and any(not a.startswith("-") for a in sys.argv[1:])):
    from ._regression import check_unittest
    check_unittest()
