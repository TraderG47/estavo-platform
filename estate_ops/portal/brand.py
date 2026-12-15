"""The ESTAVO icon in the browser tab of every page: portal, /gate, /login and the staff desk."""

FILES = "/assets/estate_ops/estate_ops"


def website_icons(context):
	"""Hook (update_website_context). A favicon chosen in Website Settings (an uploaded file) wins over ours;
	the ones Frappe and ERPNext ship under /assets/ do not."""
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
