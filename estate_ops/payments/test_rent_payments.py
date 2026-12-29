"""Rentals R3c: paying rent online. Rent goes to the building's payee, so it is its own payment: no surcharge, only the rent invoices, only where the building has an active
payee, the building (never an account) named to estavo-hooks, and the estate's books move the money straight on to the owners' liability."""
from unittest.mock import patch

import frappe
from frappe.utils import add_days, flt, today

from estate_ops.payments import accounting, paystack, sessions
from estate_ops.payments.test_payments import Base
from estate_ops.rentals import invoicing, owners
from estate_ops.utils.estate_test_fixtures import make_customer, make_invoice


class TestRentPayments(Base):
	def setUp(self):
		mail = patch("estate_ops.payments.gateway.email_system_managers")  # the gateway account's change log e-mails the System Managers at once under tests: this host's test site has no outgoing account
		mail.start()
		self.addCleanup(mail.stop)
		super().setUp()
		for target in (patch.object(owners, "enabled", return_value=True), patch("estate_ops.services.service_enabled", return_value=True)):
			target.start()
			self.addCleanup(target.stop)
		self.building = frappe.db.get_value("Unit", self.unit.name, "building")
		self.renter = make_customer(f"Renter {frappe.generate_hash(length=6)}")
		self.set_payee("active")
		self.lease = self.make_lease()
		invoicing.ensure_rent_item(self.company)

	def set_payee(self, status):
		frappe.db.set_value("Building", self.building, {"payee_status": status, "payee_account_name": "OWNERS ASSOCIATION", "payee_account": "******6789"})

	def make_lease(self):
		frappe.db.set_value("Unit", self.unit.name, "lettable", 1)
		doc = frappe.get_doc({"doctype": "Lease", "unit": self.unit.name, "start_date": add_days(today(), -30), "end_date": add_days(today(), 334), "rent_frequency": "Yearly",
		                      "rent_amount": 1200000, "renters": [{"customer": self.renter.name}]}).insert(ignore_permissions=True)
		frappe.db.set_value("Lease", doc.name, "status", "Active")
		return doc

	def rent_invoice(self, amount=250000, due=None):
		return make_invoice(self.company, self.renter.name, self.unit.name, due or today(), amount, "Rent")

	def rent_session(self, purpose="rent", amount=None, method="transfer"):
		user = self.user("Estate Administrator")
		self.mode("Demo", [user])
		frappe.set_user("Administrator")
		return sessions.start_session(self.renter.name, self.unit.name, purpose, amount, user=user, method=method)

	def test_a_renters_unit_is_the_one_they_lease(self):
		self.assertIn(self.unit.name, sessions.units_of(self.renter.name))
		other = make_customer(f"Stranger {frappe.generate_hash(length=6)}")
		self.assertNotIn(self.unit.name, sessions.units_of(other.name))

	def test_rent_can_be_paid_only_where_the_building_has_an_active_payee(self):
		self.rent_invoice()
		options = {o["purpose"]: o for o in sessions.pay_options(self.renter.name, self.unit.name)["options"]}
		self.assertEqual(options["rent"]["amount"], 250000)
		self.assertEqual((options["rent_part"]["max"], options["rent_part"]["amount"]), (250000, None))
		for status in ("disabled", "", None):
			self.set_payee(status)
			self.assertEqual([o for o in sessions.pay_options(self.renter.name, self.unit.name)["options"] if o["purpose"] in sessions.RENT_PURPOSES], [], status)

	def test_rent_is_never_in_the_estates_everything_amount_and_estate_dues_never_in_rent(self):
		self.rent_invoice(250000)
		make_invoice(self.company, self.renter.name, self.unit.name, today(), 7000, "Estate")
		options = {o["purpose"]: o for o in sessions.pay_options(self.renter.name, self.unit.name)["options"]}
		self.assertEqual(options["everything"]["amount"], 7000)
		self.assertEqual(options["rent"]["amount"], 250000)
		plan = sessions.plan_allocation(self.renter.name, self.unit.name, "rent", 250000)
		self.assertEqual(sum(p["amount"] for p in plan), 250000)
		self.assertTrue(all(frappe.db.get_value("Sales Invoice", p["invoice"], "charge_kind") == "Rent" for p in plan))

	def test_part_payment_is_within_the_minimum_and_what_is_owed_and_fills_the_oldest_period_first(self):
		old, new = self.rent_invoice(100000, add_days(today(), -60)), self.rent_invoice(100000, today())
		self.assertEqual(sessions.amount_for(self.renter.name, self.unit.name, "rent_part", 60000), 60000)
		for bad in (10, 250000, 0):
			with self.assertRaises(frappe.ValidationError):
				sessions.amount_for(self.renter.name, self.unit.name, "rent_part", bad)
		plan = sessions.plan_allocation(self.renter.name, self.unit.name, "rent_part", 130000)
		self.assertEqual([(p["invoice"], p["amount"]) for p in plan], [(old.name, 100000), (new.name, 30000)])

	def test_a_rent_session_has_no_surcharge_and_names_the_building_not_an_account(self):
		self.rent_invoice(250000)
		seen = {}
		real = paystack.PaystackAdapter.create_transfer_session

		def spy(adapter, amount_kobo, duration_seconds, reference, email, metadata=None, method="transfer"):
			seen.update(amount=amount_kobo, metadata=dict(metadata or {}))
			return real(adapter, amount_kobo, duration_seconds, reference, email, metadata, method)

		with patch.object(paystack.PaystackAdapter, "create_transfer_session", spy):
			txn = self.rent_session("rent")
		self.assertEqual((flt(txn.net_amount), flt(txn.gross_amount), flt(txn.base_fee), flt(txn.fee_vat)), (250000, 250000, 0, 0))
		self.assertEqual(seen["amount"], 25_000_000)
		self.assertEqual((seen["metadata"]["payee_building"], seen["metadata"]["rent_kobo"]), (self.building, 25_000_000))
		self.assertFalse([k for k in seen["metadata"] if "account" in k and k != "gateway_account"])  # no subaccount or bank detail ever from the site
		self.assertEqual(txn.purpose, "rent")

	def test_the_quote_for_rent_shows_no_fee(self):
		self.assertEqual(sessions.quote(self.company, 250000, "rent"), {"net": 250000, "base_fee": 0.0, "vat": 0.0, "fee": 0.0, "gross": 250000})
		self.assertGreater(sessions.quote(self.company, 250000)["gross"], 250000)  # an estate charge still carries its surcharge

	def test_a_paid_rent_settles_the_rent_invoice_and_moves_the_money_straight_to_the_owners_liability(self):
		inv = self.rent_invoice(250000)
		txn = self.rent_session("rent")
		self.pay(txn, ref="RENTPAID1")
		txn.reload()
		self.assertEqual(txn.status, "SUCCESS")
		self.assertEqual(frappe.db.get_value("Sales Invoice", inv.name, "outstanding_amount"), 0)
		clearing = frappe.db.get_value("Estate Payment Gateway Company", {"parent": self.account.name, "company": self.company}, "clearing_account")
		journal = frappe.get_all("Journal Entry", filters={"cheque_no": txn.our_ref, "docstatus": 1}, pluck="name")
		self.assertEqual(len(journal), 1)
		lines = {r.account: (r.debit, r.credit) for r in frappe.get_all("GL Entry", filters={"voucher_no": journal[0], "is_cancelled": 0}, fields=["account", "debit", "credit"])}
		liability = frappe.db.get_value("Account", {"company": self.company, "account_name": invoicing.RENT_ACCOUNT}, "name")
		self.assertEqual(lines[liability], (250000.0, 0))
		self.assertEqual(lines[clearing], (0, 250000.0))
		net_clearing = sum(flt(r.debit) - flt(r.credit) for r in frappe.get_all("GL Entry", filters={"account": clearing, "is_cancelled": 0, "voucher_no": ["in", [txn.payment_entry, journal[0]]]}, fields=["debit", "credit"]))
		self.assertEqual(net_clearing, 0)  # the estate's clearing account holds none of it

	def test_a_second_posting_of_the_same_payment_adds_nothing(self):
		self.rent_invoice(250000)
		txn = self.rent_session("rent")
		self.pay(txn, ref="RENTPAID2")
		txn.reload()
		self.assertIsNone(accounting.book_rent_to_owner(txn, txn.payment_entry))
		self.assertEqual(len(frappe.get_all("Journal Entry", filters={"cheque_no": txn.our_ref, "docstatus": 1})), 1)
		self.assertIsNone(accounting.book_shares(txn.name))  # a rent payment's fee and share are not the estate's to book

	def test_a_partly_paid_rent_leaves_the_rest_owing_and_the_status_follows(self):
		inv = self.rent_invoice(250000)
		txn = self.rent_session("rent_part", 60000)
		self.pay(txn, ref="RENTPART1")
		self.assertEqual(frappe.db.get_value("Sales Invoice", inv.name, "outstanding_amount"), 190000)

	def test_a_rent_session_that_was_given_a_surcharge_is_not_posted(self):
		inv = self.rent_invoice(250000)
		txn = self.rent_session("rent")
		frappe.db.set_value("Gateway Transaction", txn.name, {"gross_amount": 250100, "base_fee": 100})
		txn.reload()
		self.pay(txn, ref="RENTTAMPER1")
		txn.reload()
		self.assertNotEqual(txn.status, "SUCCESS")
		self.assertEqual(frappe.db.get_value("Sales Invoice", inv.name, "outstanding_amount"), 250000)
