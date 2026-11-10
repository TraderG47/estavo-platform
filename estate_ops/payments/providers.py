"""The gateway interface. Squad is the only provider today; adding another means writing an
adapter with these four methods and registering it here."""

from abc import ABC, abstractmethod


class GatewayError(Exception):
	"""The gateway refused or could not be reached."""


class GatewayAdapter(ABC):
	@abstractmethod
	def create_transfer_session(self, amount_kobo: int, duration_seconds: int, reference: str, email: str) -> dict:
		"""{account_number, account_name, bank, expected_amount (naira str), expires_at (datetime str)}"""

	@abstractmethod
	def verify_webhook(self, payload: dict, signature: str) -> bool:
		"""True when `signature` is valid for `payload` under this account's secret key."""

	@abstractmethod
	def parse_webhook(self, payload: dict) -> dict:
		"""{reference, gateway_ref, status, amount (Decimal naira), sender_name}"""

	@abstractmethod
	def query_reference(self, reference: str) -> list:
		"""The gateway's own records for one of our references: [{status, gateway_ref, amount (Decimal naira or None)}]."""


def get_adapter(account) -> GatewayAdapter:
	if account.provider == "Squad":
		from estate_ops.payments.squad import SquadAdapter

		return SquadAdapter(account)
	raise GatewayError(f"Unknown payment provider {account.provider!r}")
