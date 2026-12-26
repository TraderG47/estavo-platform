"""The NETAVO Open API v1.0.0 (frozen 26 Dec) and v1.0.1 (additive clarifications, 26 Dec) are each pinned by their SHA-256, v1.0.1 removes nothing
from v1.0.0, and the mock server generated from v1.0.1 (tools/netavo_mock.py) behaves as the contract says. The mock is tests only and runs in
process: nothing here reaches a network. The v1.0.1 behaviours are in test_netavo_v101.py."""
import hashlib
import pathlib
import sys
import unittest

REPO = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "tools"))
import netavo_mock as nm  # noqa: E402

PIN = "3f8014a002f499927a7ac89c439dcbb88f9d88b9e4148a7734cd3b3b95cbc513"  # the full SHA-256 of the frozen file (26 Dec 2026)
PIN_101 = "593546b3c890310bd7a6005f593673b81bc50d22b3e444ebe0bdffe10039b949"  # v1.0.1 (26 Dec 2026)
API = REPO / "docs/api/netavo-open-api-v1.0.0.yaml"
API_101 = REPO / "docs/api/netavo-open-api-v1.0.1.yaml"
ALL_SCOPES = ["services:read", "services:control", "billing:read", "billing:write", "usage:read", "webhooks:manage", "services:force", "services:read:basic"]


class TestThePin(unittest.TestCase):
	def test_the_frozen_file_has_the_pinned_hash(self):
		self.assertEqual(hashlib.sha256(API.read_bytes()).hexdigest(), PIN,
		                 "docs/api/netavo-open-api-v1.0.0.yaml changed: the contract is frozen; a new version is a new file")

	def test_the_pin_file_agrees_with_the_test_and_the_file(self):
		recorded = (API.parent / (API.name + ".sha256")).read_text().split()
		self.assertEqual((recorded[0], recorded[1]), (PIN, API.name))

	def test_v1_0_1_has_its_pinned_hash_too(self):
		self.assertEqual(hashlib.sha256(API_101.read_bytes()).hexdigest(), PIN_101, "docs/api/netavo-open-api-v1.0.1.yaml changed: a new version is a new file")
		recorded = (API_101.parent / (API_101.name + ".sha256")).read_text().split()
		self.assertEqual((recorded[0], recorded[1]), (PIN_101, API_101.name))

	def test_it_is_the_contract_we_think_it_is(self):
		mock = nm.MockNetavo()
		self.assertEqual((mock.spec["openapi"], mock.spec["info"]["version"]), ("3.1.0", "1.0.1"))

	def test_v1_0_1_removes_no_path_method_property_schema_or_status_of_v1_0_0(self):
		import yaml

		old, new = (yaml.safe_load(f.read_text()) for f in (API, API_101))
		missing = [f"{m} {p}" for p, ops in old["paths"].items() for m in ops if p not in new["paths"] or m not in new["paths"][p]]
		self.assertEqual(missing, [], "v1.0.1 must not remove an operation")

		def props(spec):
			out = set()
			for name, schema in spec["components"]["schemas"].items():
				for part in [schema, *(schema.get("allOf") or [])]:
					out |= {f"{name}.{prop}" for prop in (part.get("properties") or {})}
			return out

		self.assertEqual(sorted(props(old) - props(new)), [], "v1.0.1 must not remove a property")
		self.assertEqual(sorted(set(old["components"]["schemas"]) - set(new["components"]["schemas"])), [], "v1.0.1 must not remove a schema")
		for path, ops in old["paths"].items():
			for method, op in ops.items():
				if isinstance(op, dict) and "responses" in op:
					self.assertEqual(set(op["responses"]) - set(new["paths"][path][method]["responses"]), set(), f"{method} {path} lost a documented status")


class MockCase(unittest.TestCase):
	def setUp(self):
		self.mock = nm.MockNetavo()
		self.mock.add_client("estate-client", "s3cret-for-tests-only", ALL_SCOPES, allowed_reason_codes=["estate_dues_unpaid", "estate_access_hold"], per_day=3)
		self.mock.add_service("svc-1")
		self.token = self.get_token()

	def get_token(self, client="estate-client", secret="s3cret-for-tests-only", scope=None):
		form = {"grant_type": "client_credentials", "client_id": client, "client_secret": secret}
		if scope:
			form["scope"] = scope
		r = self.mock.request("POST", "/oauth/token", body=form)
		return r.body["access_token"] if r.status == 200 else None

	def call(self, method, path, body=None, key=None, token=None, query=None):
		h = {"Authorization": f"Bearer {token or self.token}"}
		if key:
			h["Idempotency-Key"] = key
		return self.mock.request(method, nm.PREFIX + path, h, body, query)

	HOLD = {"type": "suspend", "reason_code": "estate_dues_unpaid", "reason": "dues unpaid for 30 days", "requested_by": "someone", "client_reference": "ref-1"}


class TestTheMockIsTheContract(MockCase):
	def test_every_operation_has_a_route_and_answers_a_documented_status_in_the_documented_shape(self):
		self.mock.add_service("s1")
		for method, rx, template, op in self.mock.routes:
			if template in ("/oauth/token", "/services/{service_id}/holds", "/holds/{hold_id}/release", "/client"):
				continue
			path = template.replace("{service_id}", "s1").replace("{customer_id}", "c1").replace("{invoice_id}", "i1").replace("{hold_id}", "h1")
			path = path.replace("{secret_id}", "k1").replace("{subscription_id}", "w1")
			body = None
			if op.get("requestBody"):
				body = self.mock.synth(next(iter(op["requestBody"]["content"].values()))["schema"])
			with self.subTest(op=f"{method} {template}"):
				r = self.call(method, path, body, key="k-" + template)
				self.assertIn(str(r.status), op["responses"] | {"401": 0, "403": 0, "404": 0, "422": 0}, r)
				schema = self.mock.response_schema(op, r.status) if r.status < 400 else None
				if schema and r.body is not None:
					self.assertEqual(self.mock.schema_errors(schema, r.body), [], r)

	def test_the_response_to_a_hold_matches_its_schema(self):
		r = self.call("POST", "/services/svc-1/holds", self.HOLD, key="k1")
		self.assertEqual(r.status, 201)
		op = self.mock.spec["paths"]["/services/{service_id}/holds"]["post"]
		self.assertEqual(self.mock.schema_errors(self.mock.response_schema(op, 201), r.body), [])

	def test_a_forced_documented_status_is_answered_and_an_undocumented_one_is_refused(self):
		self.mock.force("POST", "/services/{service_id}/holds", 423)
		self.assertEqual(self.call("POST", "/services/svc-1/holds", self.HOLD, key="k2").status, 423)
		with self.assertRaises(ValueError):
			self.mock.force("POST", "/services/{service_id}/holds", 418)

	def test_the_mock_marks_every_reply_and_cannot_listen_anywhere_but_loopback(self):
		self.assertEqual(self.call("GET", "/client").headers["X-Netavo-Mock"], "true")
		for host in ("0.0.0.0", "10.100.56.12", "example.com", ""):
			with self.subTest(host=host), self.assertRaises(ValueError):
				nm.serve(self.mock, host)


class TestAuth(MockCase):
	def test_no_token_a_wrong_secret_and_a_missing_scope_are_refused(self):
		self.assertEqual(self.mock.request("GET", nm.PREFIX + "/client").status, 401)
		self.assertIsNone(self.get_token(secret="wrong"))
		read_only = self.get_token(scope="services:read")
		self.assertEqual(self.call("POST", "/services/svc-1/holds", self.HOLD, key="k", token=read_only).status, 403)
		self.assertEqual(self.call("GET", "/services/svc-1", token=read_only).status, 200)

	def test_a_scope_that_was_not_granted_cannot_be_asked_for(self):
		self.mock.add_client("small", "pw-for-tests-only", ["services:read"])
		self.assertIsNone(self.get_token("small", "pw-for-tests-only", scope="services:read services:control"))


class TestHolds(MockCase):
	def test_a_hold_suspends_the_service_and_a_release_restores_it(self):
		r = self.call("POST", "/services/svc-1/holds", self.HOLD, key="k1")
		hold = r.body["hold"]
		self.assertEqual((hold["state"], hold["network_state"], r.body["network_action"]), ("active", "pending", "queued"))
		self.assertEqual(self.call("GET", "/services/svc-1").body["effective_status"], "suspended")
		self.mock.apply(hold["hold_id"])
		self.assertEqual(self.call("GET", "/services/svc-1/holds").body["items"][0]["network_state"], "applied")
		rel = self.call("POST", f"/holds/{hold['hold_id']}/release", {"reason": "dues paid", "requested_by": "someone"}, key="r1")
		self.assertEqual((rel.status, rel.body["hold"]["state"]), (200, "released"))
		self.mock.apply(hold["hold_id"])  # the release's network change (v1.0.1)
		self.assertEqual(self.call("GET", "/services/svc-1").body["effective_status"], "active")
		self.assertEqual([e["type"] for e in self.mock.events], ["hold.placed", "hold.applied", "hold.released", "hold.applied", "service.restored"])

	def test_a_second_hold_is_409_unless_it_replaces_and_a_repeated_key_returns_the_first_answer(self):
		first = self.call("POST", "/services/svc-1/holds", self.HOLD, key="k1")
		again = self.call("POST", "/services/svc-1/holds", self.HOLD, key="k1")
		self.assertIs(again, first)
		self.assertEqual(len([h for h in self.mock.holds.values() if h["state"] == "active"]), 1)
		clash = self.call("POST", "/services/svc-1/holds", self.HOLD, key="k2")
		self.assertEqual((clash.status, clash.body["code"]), (409, "hold_exists"))
		swapped = self.call("POST", "/services/svc-1/holds", {**self.HOLD, "replace": True, "type": "pause"}, key="k3")
		self.assertEqual((swapped.status, swapped.body["hold"]["previous_type"]), (201, "suspend"))

	def test_a_dry_run_changes_nothing(self):
		r = self.call("POST", "/services/svc-1/holds", {**self.HOLD, "dry_run": True}, key="k1")
		self.assertEqual((r.status, r.body["dry_run"], r.body["network_action"]), (201, True, "skipped_dry_run"))
		self.assertFalse(self.mock.holds)
		self.assertEqual(self.call("GET", "/services/svc-1").body["effective_status"], "active")

	def test_refusals(self):
		self.assertEqual(self.call("POST", "/services/nope/holds", self.HOLD, key="a").status, 404)
		self.assertEqual(self.call("POST", "/services/svc-1/holds", {**self.HOLD, "reason_code": "security"}, key="b").body["code"], "reason_code_not_allowed")
		self.assertEqual(self.call("POST", "/services/svc-1/holds", {**self.HOLD, "reason": "x"}, key="c").status, 422)  # shorter than the schema allows
		self.assertEqual(self.call("POST", "/services/svc-1/holds", {k: v for k, v in self.HOLD.items() if k != "reason"}, key="d").status, 422)
		self.assertEqual(self.call("POST", "/services/svc-1/holds", self.HOLD).status, 422)  # no Idempotency-Key
		self.mock.kill_switch = True
		self.assertEqual(self.call("POST", "/services/svc-1/holds", self.HOLD, key="e").body["code"], "kill_switch")
		self.mock.kill_switch, self.mock.dry_run_only = False, True
		self.assertEqual(self.call("POST", "/services/svc-1/holds", self.HOLD, key="f").body["code"], "dry_run_only")

	def test_the_daily_cap_counts_real_holds_only(self):
		for n in range(3):
			self.mock.add_service(f"c{n}")
			self.assertEqual(self.call("POST", f"/services/c{n}/holds", {**self.HOLD, "client_reference": f"r{n}"}, key=f"k{n}").status, 201)
		self.mock.add_service("c9")
		capped = self.call("POST", "/services/c9/holds", self.HOLD, key="k9")
		self.assertEqual((capped.status, capped.body["code"]), (423, "cap_exceeded"))
		self.assertEqual(self.call("POST", "/services/c9/holds", {**self.HOLD, "dry_run": True}, key="k10").status, 201)

	def test_only_the_owner_can_release(self):
		hold = self.call("POST", "/services/svc-1/holds", self.HOLD, key="k1").body["hold"]
		self.mock.add_client("other", "other-pw-for-tests", ALL_SCOPES)
		other = self.get_token("other", "other-pw-for-tests")
		r = self.call("POST", f"/holds/{hold['hold_id']}/release", {"reason": "mine", "requested_by": "x"}, key="r", token=other)
		self.assertEqual((r.status, r.body["code"]), (409, "hold_not_owned"))
		self.assertEqual(self.call("POST", "/holds/nope/release", {"reason": "mine", "requested_by": "x"}, key="r2").status, 404)


class TestOverHttpOnLoopback(MockCase):
	def test_the_same_answers_over_a_socket(self):
		import json
		import threading
		import urllib.request

		server = nm.serve(self.mock)
		threading.Thread(target=server.serve_forever, daemon=True).start()
		self.addCleanup(server.server_close)
		self.addCleanup(server.shutdown)
		self.assertEqual(server.server_address[0], "127.0.0.1")
		req = urllib.request.Request(f"http://127.0.0.1:{server.server_address[1]}{nm.PREFIX}/client", headers={"Authorization": f"Bearer {self.token}"})
		with urllib.request.urlopen(req, timeout=10) as r:
			self.assertEqual((r.status, r.headers["X-Netavo-Mock"], json.loads(r.read())["client_id"]), (200, "true", "estate-client"))


if __name__ == "__main__":
	unittest.main()
