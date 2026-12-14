"""QR codes on access codes (browser addendum §1).

One Estate Settings switch, `send_code_qr_on_whatsapp`, controls every QR feature; it is read fresh each time.
The QR holds plain text `ESTAVO:<company abbreviation>:<code>`, not a web address: the gate checks every code on the
server anyway. Images are made when asked for and never stored or given a public address."""

import base64
import io

import frappe
from frappe.utils import cint, format_datetime
from PIL import Image, ImageDraw, ImageFont

from estate_ops.estate_ops.doctype.estate_settings.estate_settings import get_setting

PREFIX = "ESTAVO:"
SWITCH = "send_code_qr_on_whatsapp"
CAPTION_LIMIT = 1024  # WhatsApp's limit for an image caption
CLOSING = "Reply CODES to see your active codes."
SIZE = 600  # the square holding the QR, in pixels
QUIET = 4  # blank modules round it
FONT_DIR = "/usr/share/fonts/truetype/dejavu/"


def enabled(company: str) -> bool:
	return bool(company and cint(get_setting(company, SWITCH)))


def payload(company: str, code: str) -> str:
	return f"{PREFIX}{frappe.db.get_value('Company', company, 'abbr')}:{code}"


def _font(name: str, size: int):
	try:
		return ImageFont.truetype(FONT_DIR + name, size)
	except OSError:
		return ImageFont.load_default(size=size)


def qr_image(text: str, size: int = SIZE) -> Image.Image:
	"""The QR alone, black on white with its quiet zone, about `size` pixels square."""
	import pyqrcode

	matrix = pyqrcode.create(text, error="M").code
	side = len(matrix) + 2 * QUIET
	small = Image.new("L", (side, side), 255)
	for y, row in enumerate(matrix):
		for x, dark in enumerate(row):
			if dark:
				small.putpixel((x + QUIET, y + QUIET), 0)
	scale = max(1, size // side)
	return small.resize((side * scale, side * scale), Image.NEAREST)


def _png(image: Image.Image) -> bytes:
	buffer = io.BytesIO()
	image.save(buffer, format="PNG")
	return buffer.getvalue()


def card(text: str, lines: list) -> bytes:
	"""PNG: the QR with a caption band under it. `lines` = [(text, font file, size)]."""
	qr = qr_image(text)
	band = sum(size + 16 for _, _, size in lines) + 24
	image = Image.new("L", (SIZE, SIZE + band), 255)
	image.paste(qr, ((SIZE - qr.width) // 2, (SIZE - qr.height) // 2))
	draw = ImageDraw.Draw(image)
	y = SIZE
	for line, font_name, size in lines:
		font = _font(font_name, size)
		while line and draw.textlength(line, font=font) > SIZE - 40:
			line = line[:-2].rstrip() + "…"
		draw.text((SIZE // 2, y), line, fill=0, font=font, anchor="ma")
		y += size + 16
	return _png(image)


def _estate(company: str) -> str:
	return frappe.db.get_value("Company", company, "company_name") or company


def _until(doc) -> str:
	return format_datetime(doc.valid_to, "d MMM, h:mm a")


def code_card(doc) -> bytes:
	company = frappe.db.get_value("Unit", doc.unit, "company")
	return card(payload(company, doc.code), [
		(_estate(company), "DejaVuSans-Bold.ttf", 30),
		(" ".join(doc.code[i:i + 3] for i in range(0, len(doc.code), 3)), "DejaVuSansMono-Bold.ttf", 72),
		(doc.visitor or "", "DejaVuSans.ttf", 30),
		(f"Valid until {_until(doc)}", "DejaVuSans.ttf", 28),
	])


def data_uri(png: bytes) -> str:
	return "data:image/png;base64," + base64.b64encode(png).decode()


def caption(doc, closing: str = CLOSING) -> str:
	"""Written for the visitor: residents forward it as it is. The code is never cut."""
	company = frappe.db.get_value("Unit", doc.unit, "company")
	uses = (f"Special code: {doc.max_uses - doc.uses_count} of {doc.max_uses} uses remaining." if doc.code_type == "Special"
		else "Standard code: one entry only.")

	def build(visitor, closing):
		lines = [_estate(company), f"Access code: {doc.code}", f"Visitor: {visitor}", uses, f"Valid until {_until(doc)}.",
			"Show this QR or the code at the gate."]
		return "\n".join(lines) + (f"\n\n{closing}" if closing else "")

	visitor = doc.visitor or ""
	for text in (build(visitor, closing), build(visitor, "")):
		if len(text) <= CAPTION_LIMIT:
			return text
	over = len(build(visitor, "")) - CAPTION_LIMIT
	return build(visitor[: max(0, len(visitor) - over - 1)] + "…", "")[:CAPTION_LIMIT]


class CodeReply(str):
	"""A CODE / SPECIAL answer that goes out as one image message. As a string it is the plain text reply, sent if
	the picture cannot be."""

	def __new__(cls, text: str, doc):
		self = super().__new__(cls, text)
		self.doc = doc
		self.caption = caption(doc)
		return self

	def png(self) -> bytes:
		return code_card(self.doc)


def portal_card(name: str) -> dict:
	"""What the portal shows and shares for one code: the same picture and words as on WhatsApp."""
	doc = frappe.get_doc("Access Code", name)
	return {"image": data_uri(code_card(doc)), "text": caption(doc, closing=""), "filename": f"access-code-{doc.code}.png"}


def reply_for(doc, text: str) -> str:
	"""`text` as it is, or as a CodeReply when the estate has QR codes on."""
	return CodeReply(text, doc) if enabled(frappe.db.get_value("Unit", doc.unit, "company")) else text
