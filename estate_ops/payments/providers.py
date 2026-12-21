"""The gateway interface. One provider: Paystack, through estavo-hooks (spec 6). The interface stays so a test double or
a later provider plugs in the same way."""

from abc import ABC, abstractmethod


class GatewayError(Exception):
	"""The gateway refused or could not be reached."""


class GatewayAdapter(ABC):
	@abstractmethod
	def create_transfer_session(self, amount_kobo: int, duration_seconds: int, reference: str, email: str, metadata: dict | None = None,
	                            method: str = "transfer") -> dict:
		"""{checkout_url, account_number, account_name, bank, expected_amount (naira str), expires_at (datetime str)}.
		method "transfer": a one-time account shown on our page; "card": the gateway's hosted checkout."""

	@abstractmethod
	def parse_webhook(self, payload: dict) -> dict:
		"""{reference, gateway_ref, status, amount (Decimal naira), sender_name}"""

	@abstractmethod
	def query_reference(self, reference: str) -> list:
		"""The gateway's own records for one of our references: [{status, gateway_ref, amount (Decimal naira or None)}]."""


def get_adapter(account) -> GatewayAdapter:
	if account.provider == "Paystack":
		from estate_ops.payments.paystack import PaystackAdapter

		return PaystackAdapter(account)
	raise GatewayError(f"Unknown payment provider {account.provider!r}")


PROVIDER_NAMES = {"Paystack": "Paystack Payment Gateway"}


def provider_label(provider: str) -> str:
	"""How a provider is named on screen and in messages."""
	return PROVIDER_NAMES.get(provider, provider or "Payment Gateway")
