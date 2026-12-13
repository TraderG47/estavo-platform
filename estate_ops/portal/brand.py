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
