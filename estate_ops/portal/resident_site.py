"""Lock residents into the estate pages (spec §5).

A resident (Customer role, no staff role, not a guard) must never land in ERPNext's
default portal. They get: a navbar with only the resident pages, "/" and every standard
portal URL redirected to the matching estate page, and no standard portal menu.
Staff and guards are untouched."""

import frappe

from estate_ops import branding
from werkzeug.exceptions import HTTPException
from werkzeug.utils import redirect

from estate_ops.portal import landlord, pages
from estate_ops.portal.landing import AUTOMATIC_ROLES, STAFF_ROLES

# ERPNext's default portal pages -> the matching estate page.
REDIRECTS = {
	"/": "/my-estate",
	"/portal": "/my-estate",
	"/projects": "/my-estate",
	"/quotations": "/my-estate",
	"/orders": "/my-estate",
	"/invoices": "/my-estate/invoices",
	"/shipments": "/my-estate",
	"/issues": "/my-estate/issues",
	"/addresses": "/my-estate/home",
	"/timesheets": "/my-estate",
	"/material-requests": "/my-estate",
	"/me": "/my-estate/profile",
	"/third_party_apps": "/my-estate",
	# the other standard portal menu items
	"/project": "/my-estate",
	"/supplier-quotations": "/my-estate",
	"/purchase-orders": "/my-estate",
	"/purchase-invoices": "/my-estate",
	"/rfq": "/my-estate",
}


class ResidentRedirect(HTTPException):
	code = 302
	description = "Redirecting to the resident portal"

	def __init__(self, location):
		super().__init__(self.description)
		self.location = location

	def get_response(self, environ=None, scope=None):
		return redirect(self.location, 302)


def is_resident(user: str | None = None) -> bool:
	user = user or frappe.session.user
	if user == "Guest":
		return False
	roles = set(frappe.get_roles(user)) - AUTOMATIC_ROLES
	return "Customer" in roles and not (roles & STAFF_ROLES) and roles != {"Security Gate"} and "System Manager" not in roles


def redirect_target(path: str) -> str | None:
	path = (path or "/").split("?")[0]
	path = "/" if path == "/" else path.rstrip("/")
	for source, target in REDIRECTS.items():
		if path == source or (source != "/" and path.startswith(source + "/")):
			return target
	return None


def before_request():
	"""Hook: residents asking for ERPNext's default portal pages are sent to ours."""
	request = getattr(frappe.local, "request", None)
	if not request or request.method not in ("GET", "HEAD") or request.path.startswith("/api/"):
		return
	target = redirect_target(request.path)
	if target and is_resident():
		raise ResidentRedirect(target)


def update_website_context(context):
	"""Hook: the resident navbar. Brand and Home go to /my-estate; the menu is the resident pages only."""
	if not is_resident():
		return
	context.brand_html = frappe.utils.escape_html(branding.estate_name())
	context.home_page = "/my-estate"
	from estate_ops import services

	menu = [(label, url) for label, url in pages.MENU if label not in ("Log out",) and services.page_enabled(url)]
	if landlord.units_for_user():
		menu.insert(1, ("My properties", "/my-estate/properties"))
	from estate_ops.announcements import board

	unread = board.unread()
	if unread:
		menu = [(f"{label} ({unread})" if url == "/my-estate/notices" else label, url) for label, url in menu]
	context.top_bar_items = [{"label": label, "url": url} for label, url in menu]
	context.post_login = [{"label": "Profile", "url": "/my-estate/profile"}, {"label": "Log out", "url": "/logout"}]
	context.show_sidebar = 0
	context.sidebar_items = []


def disable_default_portal_menu():
	"""after_migrate: switch off every standard ERPNext portal menu item (ERPNext re-syncs
	them on migrate), so the default sidebar is gone."""
	if not frappe.db.exists("DocType", "Portal Settings"):
		return
	frappe.db.sql("update `tabPortal Menu Item` set enabled = 0 where parent = 'Portal Settings'")
	frappe.db.commit()
	frappe.clear_cache()
