"""Company and Estate Settings for one tenant site, from its registry entry. Idempotent.

Run by ops/provision_tenant.sh inside the backend container, from the bench's sites/ directory:
    ../env/bin/python - <site> '<json from the registry>'   (this file on stdin)

* ERPNext's setup wizard, headless, only if the site hasn't completed it: the tenant's Company (abbreviation = short
  code), country, currency, time zone, standard chart of accounts, the current calendar fiscal year. No user is created
  (no email is passed); operators sign in as Administrator until named System Manager logins are added.
* Estate Settings for that Company, if missing.
Prints one JSON line of what it found and did. Never prints a secret.
"""
import json
import sys

import frappe

site, cfg = sys.argv[1], json.loads(sys.argv[2])
assert cfg["site"] == site, "registry site name and target site differ"

frappe.init(site=site, sites_path=".")
frappe.connect()
done = []
try:
	frappe.set_user("Administrator")
	from frappe.utils import getdate, nowdate

	if not frappe.is_setup_complete():
		from frappe.desk.page.setup_wizard.setup_wizard import setup_complete

		year = getdate(nowdate()).year
		# Frappe v16 marks its own wizard complete when the site is created, so the app stages take country, time zone and
		# currency from System Settings, not from what we pass (set_missing_values): set them first, or the wizard fails
		# with "Global Defaults: default_currency" (found in the 25 Dec onboarding dry run).
		frappe.db.set_single_value("System Settings", {"country": cfg["country"], "time_zone": cfg["time_zone"],
		                                               "currency": cfg["currency"], "language": "en"})
		frappe.db.commit()
		result = setup_complete({
			"language": "English",
			"country": cfg["country"],
			"timezone": cfg["time_zone"],
			"currency": cfg["currency"],
			"company_name": cfg["company"],
			"company_abbr": cfg["abbr"],
			"chart_of_accounts": "Standard",
			"fy_start_date": f"{year}-01-01",
			"fy_end_date": f"{year}-12-31",
			"setup_demo": 0,
			"enable_telemetry": 0,
		})
		if (result or {}).get("status") != "ok" or not frappe.is_setup_complete():
			raise SystemExit(f"setup wizard did not complete: {result}")
		done.append("setup wizard")

	company = cfg["company"]
	if not frappe.db.exists("Company", company):
		raise SystemExit(f"Company {company!r} is missing after setup: another company name was used on this site")
	abbr = frappe.db.get_value("Company", company, "abbr")
	if abbr != cfg["abbr"]:
		raise SystemExit(f"Company {company!r} has abbreviation {abbr!r}, the registry says {cfg['abbr']!r}")

	# the tenant type, from the registry (only the Master changes it): what the site is entitled to (spec 8.1)
	from frappe.installer import update_site_config

	if frappe.conf.get("estavo_tenant_type") != cfg["tenant_type"]:
		update_site_config("estavo_tenant_type", cfg["tenant_type"])
		frappe.local.conf.estavo_tenant_type = cfg["tenant_type"]
		done.append(f"tenant type {cfg['tenant_type']}")

	# WhatsApp (spec 5): the number, its WABA and whose WABA it is, from the registry; no number = email-only
	wa = cfg.get("whatsapp") or {}
	wanted = {"estavo_whatsapp": 1 if wa.get("phone_number_id") else 0,
		"whatsapp_phone_number_id": str(wa.get("phone_number_id") or ""),
		"whatsapp_business_account_id": str(wa.get("waba_id") or ""), "whatsapp_waba": wa.get("waba") or ""}
	for key, value in wanted.items():
		if frappe.conf.get(key) != value:
			update_site_config(key, value)
			frappe.local.conf[key] = value
			done.append(key)

	if not cfg.get("staging") and frappe.conf.get("estavo_staff_2fa") is None:  # a real estate requires staff two-factor from the start (Q63)
		update_site_config("estavo_staff_2fa", 1)
		frappe.local.conf["estavo_staff_2fa"] = 1
		from estate_ops import staff_2fa

		staff_2fa.apply()
	if bool(frappe.conf.get("estavo_staging")) != bool(cfg.get("staging")):  # demo data goes only where this is set
		update_site_config("estavo_staging", 1 if cfg.get("staging") else 0)
		done.append(f"staging {bool(cfg.get('staging'))}")

	if not frappe.db.exists("Estate Settings", company):
		from estate_ops.estate_ops.doctype.estate_settings.estate_settings import NEW_ESTATE_VALUES

		frappe.get_doc({"doctype": "Estate Settings", "company": company, **NEW_ESTATE_VALUES}).insert(ignore_permissions=True)  # a new estate: LAWMA off
		from estate_ops import services

		services.apply_defaults(company, cfg["tenant_type"])  # once: afterwards only the estate changes them
		from estate_ops.whatsapp import template_api

		template_api.seed_mapping(company, cfg["tenant_type"])  # once: the estate's mapping is its own from here
		done.append("Estate Settings")

	# the neutral ESTAVO default showing the estate's own name: Frappe's site names and email footer follow it
	from estate_ops import branding

	if frappe.db.get_single_value("Website Settings", "app_name") != branding.settings(company).portal_title:
		branding.sync_site(frappe.get_doc("Estate Settings", company))
		done.append("branding")

	frappe.db.commit()
	print(json.dumps({
		"site": site,
		"setup_complete": bool(frappe.is_setup_complete()),
		"companies": frappe.get_all("Company", pluck="name"),
		"estate_settings": frappe.get_all("Estate Settings", pluck="name"),
		"time_zone": frappe.db.get_single_value("System Settings", "time_zone"),
		"tenant_type": frappe.conf.get("estavo_tenant_type"),
		"did": done or ["nothing (already set up)"],
	}))
finally:
	frappe.destroy()
