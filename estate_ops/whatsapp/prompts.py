"""The number-confirmation prompt: the same wording whether it goes as a free-form interactive message
inside the 24-hour window (the normal case) or as the approved template `estavo_number_confirmation`
outside it."""

import frappe

from estate_ops import branding

from estate_ops.utils.address import unit_address

# Exactly the template body, with Meta's {{1}} {{2}} variables.
NUMBER_CONFIRMATION_BODY = (
	"Account update: this WhatsApp number has been added to the resident record of {{1}}, {{2}}. "
	"Reply YES to confirm it is your number, or NO if it is not. "
	"This number will not receive estate notices or access codes until it is confirmed."
)
NUMBER_CONFIRMATION_FOOTER = "Estate office"
BUTTONS = ("YES", "NO")


class ButtonPrompt(str):
	"""A reply that is sent as an interactive message with YES / NO buttons (it still reads as plain text:
	typed YES / NO work exactly like the buttons)."""

	buttons = BUTTONS
	footer = NUMBER_CONFIRMATION_FOOTER


def owner_confirmation(name: str, addresses: list) -> str:
	return (
		f"{branding.estate_name()}: are you {name}, owner of {', '.join(addresses)}? "
		"Reply YES to confirm it is your number, or NO if it is not. "
		"This number will not receive estate notices until it is confirmed."
	)


def render(name: str, address: str) -> str:
	return NUMBER_CONFIRMATION_BODY.replace("{{1}}", name).replace("{{2}}", address)


def confirmation_params(row) -> list:
	"""[{{1}}, {{2}}]: the person's name and the unit, for the template and the free-form text alike."""
	name = frappe.db.get_value("Contact", row.contact, "full_name") or frappe.db.get_value("Contact", row.contact, "first_name") or "this resident"
	return [name, unit_address(row.unit)]


def confirmation_text(row) -> str:
	return render(*confirmation_params(row))
