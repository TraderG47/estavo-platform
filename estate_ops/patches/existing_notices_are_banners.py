"""The notices that exist before announcements are banners, already published (spec addendum §0): still on the board."""

import frappe


def execute():
	frappe.db.sql("update `tabEstate Notice` set type = 'Banner', status = 'Published' where ifnull(type, '') = ''")
