"""The gateway interface. Two providers: Squad (a pool of dynamic virtual accounts) and Paystack (Pay with Transfer, one
temporary account per payment). Adding another means writing an adapter with these methods and registering it here.

Signatures differ by provider. Squad signs three fields of the parsed JSON, so its `verify_webhook(payload, signature)` takes the
payload and one header value. Paystack signs the RAW body, so its `verify_webhook(raw_bytes, headers)` takes the raw bytes and a dict
of the two signature headers. Each provider's webhook endpoint calls its own adapter; nothing calls them generically."""

from abc import ABC, abstractmethod


class GatewayError(Exception):
	"""The gateway refused or could not be reached."""


class GatewayAdapter(ABC):
	@abstractmethod
	def create_transfer_session(self, amount_kobo: int, duration_seconds: int, reference: str, email: str, metadata: dict | None = None) -> dict:
		"""{account_number, account_name, bank, expected_amount (naira str), expires_at (datetime str)}. `metadata` ({unit, purpose,
		gateway_account, environment}) is passed to gateways that carry it (Paystack); Squad ignores it."""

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
	if account.provider == "Paystack":
		from estate_ops.payments.paystack import PaystackAdapter

		return PaystackAdapter(account)
	raise GatewayError(f"Unknown payment provider {account.provider!r}")


PROVIDER_NAMES = {"Squad": "Squad Payment Gateway", "Paystack": "Paystack Payment Gateway"}


def provider_label(provider: str) -> str:
	"""How a provider is named on screen and in messages: "Squad Payment Gateway", "Paystack Payment Gateway"."""
	return PROVIDER_NAMES.get(provider, f"{provider} Payment Gateway")
