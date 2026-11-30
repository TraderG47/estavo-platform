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
	def create_pool_account(self) -> dict:
		"""Provision one transfer account in the gateway's pool: {ok, status, message}."""

	@abstractmethod
	def query_pool_count(self) -> int | None:
		"""How many pool accounts the gateway says exist, or None when it cannot tell."""

	@abstractmethod
	def query_reference(self, reference: str) -> list:
		"""The gateway's own records for one of our references: [{status, gateway_ref, amount (Decimal naira or None)}]."""

	def webhook_logs(self) -> list:
		"""The gateway's log of webhooks it could not deliver: [{squad_ref, id, payload}]. Not every gateway has one."""
		return []

	def delete_webhook_log(self, squad_ref: str) -> bool:
		return False


def get_adapter(account) -> GatewayAdapter:
	if account.provider == "Squad":
		from estate_ops.payments.squad import SquadAdapter

		return SquadAdapter(account)
	raise GatewayError(f"Unknown payment provider {account.provider!r}")
