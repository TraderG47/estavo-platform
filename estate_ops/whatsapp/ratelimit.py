import frappe


def check_rate_limit(key: str, limit: int = 5, window_seconds: int = 3600) -> bool:
	"""Returns True if under the limit (and counts this call), False if the
	limit's been hit. Used for LOGIN/RESET, which call core login-link/
	reset-key generation directly rather than through Frappe's own
	rate-limited whitelisted endpoints — so bypass means no rate limit
	unless we add one ourselves here."""
	cache_key = f"estate_ops_ratelimit:{key}"
	count = frappe.cache.get_value(cache_key) or 0
	if count >= limit:
		return False
	frappe.cache.set_value(cache_key, count + 1, expires_in_sec=window_seconds)
	return True
