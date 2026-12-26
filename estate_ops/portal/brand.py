"""The ESTAVO icon in the browser tab of every page: portal, /gate, /login and the staff desk."""

FILES = "/assets/estate_ops/estate_ops"


def website_icons(context):
	"""Hook (update_website_context). The estate's own branding from its site (spec section 7): its favicon if one
	is uploaded in Estate Settings, its name and description. A favicon chosen in Website Settings (an uploaded file)
	wins over ours; the ones Frappe and ERPNext ship under /assets/ do not."""
	import frappe

	from estate_ops import branding

	brand = branding.settings()
	from estate_ops.whatsapp import channel

	context["whatsapp_on"] = channel.enabled()  # an email-only site never tells a resident to use WhatsApp (spec 5)
	context["estavo_brand"] = brand
	if not context.get("description"):
		context["description"] = brand.meta_description
	request = getattr(frappe.local, "request", None)
	if request is not None and request.path == "/login":
		# the estate's sign-in text, set on the heading Frappe's login page renders
		context["head_html"] = (context.get("head_html") or "") + (
			"<script>document.addEventListener('DOMContentLoaded',function(){var h=document.querySelector('.page-card-head h4');"
			f"if(h)h.textContent={frappe.as_json(brand.login_text).replace('<', '\\u003c')};}});</script>")
	if brand.favicon:
		context["favicon"] = brand.favicon
		return
	if not (context.get("favicon") or "/assets/").startswith("/assets/"):
		return
	context["favicon"] = f"{FILES}/favicon.ico"
	links = "".join(f'<link rel="icon" type="image/png" sizes="{n}x{n}" href="{FILES}/favicon-{n}.png">' for n in (32, 16))
	context["head_html"] = (context.get("head_html") or "") + links


LOGO = "/files/estavo-logo-login.png"


def set_splash_image():
	"""Hook (after_migrate). The desk's sign-in splash shows the ESTAVO logo. Only fills Website Settings > Splash Image
	when it is empty and the logo file is on this site, so a splash image chosen on the desk is never replaced."""
	import frappe

	if frappe.db.get_single_value("Website Settings", "splash_image"):
		return False
	if not frappe.db.exists("File", {"file_url": LOGO}):
		return False
	frappe.db.set_single_value("Website Settings", "splash_image", LOGO)
	return True
