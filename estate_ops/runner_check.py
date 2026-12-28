"""The short-lived credential check_stack presents to the console's own `reachable` endpoint (and nothing else knows): an HMAC of the current hour under the
ops runner's key, so only a holder of that key (the ops user on the host, or the console's own container) can make it. Standard library only: ops/runner.py
and the console both import this one file, so they cannot drift apart."""
import hashlib
import hmac
import time


def token(key: bytes, when: float | None = None) -> str:
	hour = int((time.time() if when is None else when) // 3600)
	return hmac.new(key, f"estavo-check:{hour}".encode(), hashlib.sha256).hexdigest()


def valid(key: bytes, given: str, when: float | None = None) -> bool:
	"""This hour's token or the previous hour's (a check that runs across the hour change)."""
	now = time.time() if when is None else when
	return bool(given) and any(hmac.compare_digest(str(given), token(key, t)) for t in (now, now - 3600))
