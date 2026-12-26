"""NETAVO Open API v1.0.1 (26 Dec 2026): the clarifications the ESTAVO client will rely on, each checked against the mock generated from the contract.
Tests only: the mock runs in process and nothing here reaches a network."""
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from test_netavo_contract import MockCase  # noqa: E402


class TestRelease(MockCase):
	"""(1) hold.released, then hold.applied or hold.failed for the release (the hold's state tells it from placing), then service.restored."""

	def placed(self):
		hold = self.call("POST", "/services/svc-1/holds", self.HOLD, key="k1").body["hold"]
		self.mock.apply(hold["hold_id"])
		return hold["hold_id"]

	def release(self, hold_id):
		return self.call("POST", f"/holds/{hold_id}/release", {"reason": "dues paid", "requested_by": "someone"}, key="r1")

	def test_a_release_is_pending_until_it_is_applied_and_only_then_is_the_internet_back(self):
		hold_id = self.placed()
		rel = self.release(hold_id)
		self.assertEqual((rel.body["hold"]["state"], rel.body["hold"]["network_state"]), ("released", "pending"))
		self.assertEqual(self.call("GET", "/services/svc-1").body["effective_status"], "suspended")
		self.assertNotIn("service.restored", [e["type"] for e in self.mock.events])
		self.mock.apply(hold_id)
		self.assertEqual(self.mock.events[-1]["type"], "service.restored")
		self.assertEqual(self.call("GET", "/services/svc-1").body["effective_status"], "active")

	def test_the_events_tell_placing_from_releasing_by_the_hold_state(self):
		hold_id = self.placed()
		self.release(hold_id)
		self.mock.apply(hold_id)
		self.assertEqual([e["data"]["state"] for e in self.mock.events if e["type"] == "hold.applied"], ["active", "released"])

	def test_a_failed_release_leaves_the_hold_released_and_sends_no_service_restored(self):
		hold_id = self.placed()
		self.release(hold_id)
		self.mock.apply(hold_id, ok=False)
		last = self.mock.events[-1]
		self.assertEqual((last["type"], last["data"]["state"]), ("hold.failed", "released"))
		self.assertEqual(self.mock.holds[hold_id]["state"], "released")
		self.assertNotIn("service.restored", [e["type"] for e in self.mock.events])

	def test_service_restored_is_not_sent_while_something_else_keeps_the_service_suspended(self):
		hold_id = self.placed()
		self.mock.services["svc-1"]["suspension_reasons"].append({"source": "customer_request"})
		self.release(hold_id)
		self.mock.apply(hold_id)
		self.assertNotIn("service.restored", [e["type"] for e in self.mock.events])
		self.assertEqual(self.call("GET", "/services/svc-1").body["effective_status"], "suspended")


class TestClientUpdated(MockCase):
	"""(2) data.changes lists are {field, added, removed}, single values {field, old, new}; data_scope items are {kind, code, name}."""

	def test_the_contract_shapes_are_accepted(self):
		scope = {"kind": "estate", "code": "E1", "name": "An Estate"}
		self.mock.client_updated([{"field": "data_scope", "added": [scope], "removed": []}, {"field": "name", "old": "A", "new": "B"}])
		self.assertEqual(self.mock.events[-1]["type"], "client.updated")

	def test_bare_codes_in_data_scope_are_refused(self):
		with self.assertRaises(ValueError):
			self.mock.client_updated([{"field": "data_scope", "added": ["E1"], "removed": []}])

	def test_a_code_is_unique_only_within_its_kind_so_matching_uses_kind_and_code(self):
		a, b = {"kind": "estate", "code": "X1", "name": "One"}, {"kind": "building", "code": "X1", "name": "Two"}
		self.assertNotEqual((a["kind"], a["code"]), (b["kind"], b["code"]))
		self.mock.client_updated([{"field": "data_scope", "added": [a, b], "removed": []}])


class TestTokenErrors(MockCase):
	"""(3) ask only for the scopes the mode needs; 400 invalid_scope = not granted (no retry); 401 invalid_client = bad credentials (no retry)."""

	def test_a_scope_that_is_not_granted_is_400_invalid_scope(self):
		self.mock.add_client("small", "pw-for-tests-only", ["services:read"])
		r = self.mock.request("POST", "/oauth/token", body={"grant_type": "client_credentials", "client_id": "small", "client_secret": "pw-for-tests-only",
		                                                      "scope": "services:read services:control"})
		self.assertEqual((r.status, r.body["error"], r.body["code"]), (400, "invalid_scope", "scope_missing"))
		self.assertEqual(self.mock.schema_errors(self.mock.spec["components"]["schemas"]["TokenError"], r.body), [])

	def test_bad_credentials_are_401_invalid_client(self):
		r = self.mock.request("POST", "/oauth/token", body={"grant_type": "client_credentials", "client_id": "estate-client", "client_secret": "wrong"})
		self.assertEqual((r.status, r.body["error"], r.body["code"]), (401, "invalid_client", "token_invalid"))

	def test_an_unsupported_grant_is_400(self):
		r = self.mock.request("POST", "/oauth/token", body={"grant_type": "password", "client_id": "estate-client", "client_secret": "x"})
		self.assertEqual((r.status, r.body["error"]), (400, "unsupported_grant_type"))

	def test_only_the_scopes_asked_for_are_granted_and_a_call_beyond_them_is_403(self):
		token = self.get_token(scope="services:read")
		self.assertEqual(self.call("GET", "/services/svc-1", token=token).status, 200)
		self.assertEqual(self.call("POST", "/services/svc-1/holds", self.HOLD, key="k", token=token).body["code"], "scope_missing")

	def test_an_expired_token_is_401_token_expired(self):
		self.mock.expire(self.token)
		r = self.call("GET", "/client")
		self.assertEqual((r.status, r.body["code"]), (401, "token_expired"))

	def test_every_reply_carries_the_contract_version(self):
		self.assertEqual(self.call("GET", "/client").headers["Netavo-Version"], "1.0.1")


class TestBulk(MockCase):
	"""(4) 422 = structural error, nothing ran; otherwise per item ok or error; the 423 cap is all-or-nothing."""

	def bulk(self, body):
		return self.call("POST", "/holds/bulk", body)

	def item(self, key, service="svc-1", **hold):
		return {"item_key": key, "service_id": service, "hold": {**self.HOLD, "client_reference": f"ref-{key}", **hold}}

	def test_structural_errors_refuse_everything_with_422_and_nothing_runs(self):
		good = self.item("a")
		for body in ({"items": [good]}, {"action": "nope", "items": [good]}, {"action": "place", "items": "x"},
		             {"action": "place", "items": [good, self.item("a")]}, {"action": "place", "items": [{"service_id": "svc-1", "hold": self.HOLD}]},
		             {"action": "place", "items": [good], "dry_run": "yes"}, {"action": "place", "items": [self.item(str(n)) for n in range(501)]}):
			with self.subTest(body=str(body)[:60]):
				self.assertEqual(self.bulk(body).status, 422)
		self.assertFalse(self.mock.holds)

	def test_everything_else_is_per_item_while_the_other_items_run(self):
		self.mock.add_service("svc-2")
		self.mock.clients["estate-client"]["per_day"] = 100
		items = [self.item("a"), self.item("b", service="nope"), self.item("c", service="svc-2", reason_code="security"),
		         {"item_key": "d", "service_id": "svc-2", "hold": {"type": "suspend"}}]
		r = self.bulk({"action": "place", "items": items})
		self.assertEqual(r.status, 200)
		by_key = {x["item_key"]: x for x in r.body["results"]}
		self.assertTrue(by_key["a"]["ok"])
		self.assertEqual((by_key["b"]["ok"], by_key["b"]["error"]["code"]), (False, "service_not_found"))
		self.assertEqual((by_key["c"]["ok"], by_key["c"]["error"]["code"]), (False, "reason_code_not_allowed"))
		self.assertFalse(by_key["d"]["ok"])  # a malformed hold is that item's error, not the whole request's
		self.assertEqual(len(self.mock.holds), 1)

	def test_hold_exists_is_per_item(self):
		self.call("POST", "/services/svc-1/holds", self.HOLD, key="k1")
		r = self.bulk({"action": "place", "items": [self.item("a")]})
		self.assertEqual((r.status, r.body["results"][0]["ok"], r.body["results"][0]["error"]["code"]), (200, False, "hold_exists"))

	def test_the_cap_is_all_or_nothing_with_423(self):
		for n in range(4):
			self.mock.add_service(f"c{n}")
		r = self.bulk({"action": "place", "items": [self.item(f"i{n}", service=f"c{n}") for n in range(4)]})  # the cap is 3 a day
		self.assertEqual((r.status, r.body["code"]), (423, "cap_exceeded"))
		self.assertFalse(self.mock.holds)

	def test_each_release_item_has_its_own_result(self):
		hold = self.call("POST", "/services/svc-1/holds", self.HOLD, key="k1").body["hold"]
		r = self.bulk({"action": "release", "items": [{"item_key": "r1", "hold_id": hold["hold_id"], "release": {"reason": "dues paid", "requested_by": "x"}},
		                                              {"item_key": "r2", "hold_id": "nope", "release": {"reason": "dues paid", "requested_by": "x"}}]})
		self.assertEqual([(x["item_key"], x["ok"]) for x in r.body["results"]], [("r1", True), ("r2", False)])


class TestWebhookHealth(MockCase):
	"""(5) GET /webhooks carries status and last_success_at; a client alerts when it is not active or the last success is over 24 hours old."""

	def test_the_listing_follows_the_schema(self):
		self.mock.add_subscription("w1", "active", self.mock.now().isoformat())
		self.mock.add_subscription("w2", "failing", None)
		r = self.call("GET", "/webhooks")
		self.assertEqual(r.status, 200)
		self.assertEqual([(s["subscription_id"], s["status"]) for s in r.body["data"]], [("w1", "active"), ("w2", "failing")])
		op = self.mock.spec["paths"]["/webhooks"]["get"]
		self.assertEqual(self.mock.schema_errors(self.mock.response_schema(op, 200), r.body), [])

	def test_the_statuses_are_active_failing_and_disabled_only(self):
		schema = self.mock.spec["components"]["schemas"]["WebhookSubscription"]
		self.assertEqual(schema["properties"]["status"]["enum"], ["active", "failing", "disabled"])


if __name__ == "__main__":
	unittest.main()
