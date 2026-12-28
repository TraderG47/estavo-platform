"""Rent module R2b: NIN verification behind a provider interface (rent spec 17.3 and 17.8, decision 4).

The provider is chosen in config (Estate Settings, set by ESTAVO), never hard-coded: a provider is a class with `lookup(nin, full_name, date_of_birth)` that returns what the
register holds (`register_name`, `register_dob`, `reference`) or raises `ProviderDown`. The comparison with what the renter entered is OURS, in `compare`, so every provider is
judged the same way: Match, Partial match or No match. Nothing here stores the NIN or the photo a provider may return: the caller keeps only the result, the reference, the date
and the matched name. Until a real provider is signed up (Monnify first, Dojah as the alternative; Q open) only the Test provider exists."""

import re

MATCH, PARTIAL, NO_MATCH = "Match", "Partial match", "No match"


class ProviderDown(Exception):
	"""The provider could not answer. The registration is kept as "NIN check pending" and retried; it is never approved on this."""


def words(name) -> list:
	return [w for w in re.split(r"[^a-z]+", (name or "").lower()) if w]


def compare(entered_name: str, register_name: str, entered_dob=None, register_dob=None) -> str:
	"""Match: the same words (any order) and the same date of birth when the register gives one. Partial: at least one name word in common, or the names match but the
	date does not. No match otherwise."""
	a, b = set(words(entered_name)), set(words(register_name))
	if not a or not b:
		return NO_MATCH
	dob_ok = not (entered_dob and register_dob) or str(entered_dob) == str(register_dob)
	if a == b:
		return MATCH if dob_ok else PARTIAL
	return PARTIAL if a & b else NO_MATCH


class Provider:
	name = ""

	def lookup(self, nin: str, full_name: str, date_of_birth) -> dict:
		raise NotImplementedError


class TestProvider(Provider):
	"""Checks nothing real. The first digit of the NIN decides the answer, so tests and the demo estate can show every outcome:
	1 = the register holds the same name; 2 = the first name only; 3 = a different person; 0 = the provider is down."""

	name = "Test"

	def lookup(self, nin, full_name, date_of_birth):
		first = nin[:1]
		if first == "0":
			raise ProviderDown("the test provider is down")
		name = {"1": full_name, "2": (words(full_name) or [""])[0].title()}.get(first, "Someone Else")
		return {"register_name": name, "register_dob": str(date_of_birth) if first in "12" else None, "reference": "TEST-" + nin[-4:]}


PROVIDERS = {"Test": TestProvider}


def provider_for(company: str) -> Provider:
	import frappe

	chosen = frappe.db.get_value("Estate Settings", company, "nin_provider") or "Test"
	return PROVIDERS[chosen]()


def check(company: str, nin: str, full_name: str, date_of_birth) -> dict:
	"""{status, reference, matched_name, provider}. Raises ProviderDown."""
	provider = provider_for(company)
	found = provider.lookup(nin, full_name, date_of_birth)
	return {"status": compare(full_name, found.get("register_name"), date_of_birth, found.get("register_dob")), "reference": found.get("reference"),
		"matched_name": found.get("register_name"), "provider": provider.name}
