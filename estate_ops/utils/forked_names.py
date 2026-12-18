"""The names of the estate this code was forked from, which nothing the release shows may contain (spec section 7).
Used by the acceptance checks only: this file and the two migration patches are the only places they are written."""

import re

PATTERN = re.compile(r"kingsbay|willcrown|\bKBE\b", re.IGNORECASE)
SHELL_PATTERN = r"kingsbay|willcrown|\bkbe\b"  # for grep -Ei (ops/check_generic.sh keeps its own copy)
