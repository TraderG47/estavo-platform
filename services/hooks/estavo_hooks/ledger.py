"""The platform ledger (spec 4.1): estavo-hooks' own append-only store, never a tenant site. Raw events, both shares of
every payment, the subaccount and DVA maps. Rows are only ever inserted; triggers refuse UPDATE and DELETE except the
forwarding state of an event."""

import json
import sqlite3
import threading
import time

SCHEMA = """
create table if not exists events (
	id integer primary key, received_at real not null, ip text, valid integer not null, reason text,
	event text, reference text, tenant text, raw text, forwarded integer not null default 0, forward_error text,
	environment text not null default 'test');
create table if not exists shares (
	reference text primary key, tenant text not null, txn_id text, currency text, amount integer not null,
	paystack_fee integer not null, flexsource_share integer not null, estate_share integer not null,
	subaccount text, paid_at text, recorded_at real not null, note text, environment text not null default 'test');
create table if not exists subaccounts (
	id integer primary key, tenant text not null, code text not null, verified integer not null, at real not null, by text,
	environment text not null default 'test');
create table if not exists dvas (
	account_number text primary key, tenant text not null, customer_code text, customer text, bank text, at real not null,
	paystack_id text, preferred_bank text, environment text not null default 'test');
create table if not exists dva_states (
	id integer primary key, account_number text not null, tenant text not null, state text not null, reason text, at real not null);
create table if not exists refunds (
	id integer primary key, tenant text not null, reference text not null, amount integer, status text, at real not null, by text,
	environment text not null default 'test');
create table if not exists self_tests (
	nonce text primary key, tenant text not null, environment text not null, created_at real not null);
create table if not exists self_test_results (
	id integer primary key, nonce text not null unique, at real not null, result text not null);
create trigger if not exists self_tests_no_update before update on self_tests begin select raise(abort, 'append-only'); end;
create trigger if not exists self_tests_no_delete before delete on self_tests begin select raise(abort, 'append-only'); end;
create trigger if not exists self_test_results_no_update before update on self_test_results begin select raise(abort, 'append-only'); end;
create trigger if not exists self_test_results_no_delete before delete on self_test_results begin select raise(abort, 'append-only'); end;
create trigger if not exists shares_no_update before update on shares begin select raise(abort, 'append-only'); end;
create trigger if not exists shares_no_delete before delete on shares begin select raise(abort, 'append-only'); end;
create trigger if not exists subaccounts_no_update before update on subaccounts begin select raise(abort, 'append-only'); end;
create trigger if not exists subaccounts_no_delete before delete on subaccounts begin select raise(abort, 'append-only'); end;
create trigger if not exists dvas_no_update before update on dvas begin select raise(abort, 'append-only'); end;
create trigger if not exists dvas_no_delete before delete on dvas begin select raise(abort, 'append-only'); end;
create trigger if not exists dva_states_no_update before update on dva_states begin select raise(abort, 'append-only'); end;
create trigger if not exists dva_states_no_delete before delete on dva_states begin select raise(abort, 'append-only'); end;
create trigger if not exists refunds_no_delete before delete on refunds begin select raise(abort, 'append-only'); end;
create trigger if not exists events_no_delete before delete on events begin select raise(abort, 'append-only'); end;
create trigger if not exists events_only_forwarding before update on events
	when new.raw is not old.raw or new.valid is not old.valid or new.reference is not old.reference or new.tenant is not old.tenant
	begin select raise(abort, 'append-only'); end;
"""


class Ledger:
	def __init__(self, path):
		self.path = str(path)
		self._lock = threading.Lock()
		with self._conn() as c:
			c.executescript(SCHEMA)
			added = [("shares", "note text")] + [(t, "environment text not null default 'test'")  # phase 3b: test and live apart
			         for t in ("events", "shares", "subaccounts", "dvas", "refunds")]
			for table, column in added:  # columns added after the first deployment (every existing row was made on test keys)
				if column.split()[0] not in {r["name"] for r in c.execute(f"pragma table_info({table})")}:
					c.execute(f"alter table {table} add column {column}")

	def _conn(self):
		c = sqlite3.connect(self.path, timeout=30, isolation_level=None)
		c.row_factory = sqlite3.Row
		c.execute("pragma journal_mode=wal")
		c.execute("pragma synchronous=normal")  # WAL + normal: durable at checkpoints, far fewer fsyncs on a busy disk
		return c

	def _write(self, sql, args=()):
		with self._lock, self._conn() as c:
			return c.execute(sql, args).lastrowid

	def query(self, sql, args=()):
		with self._conn() as c:
			return [dict(r) for r in c.execute(sql, args).fetchall()]

	# -- events ---------------------------------------------------------------------------------------------------
	def add_event(self, *, ip, valid, reason="", event="", reference="", tenant="", raw=None, environment="test") -> int:
		return self._write("insert into events (received_at, ip, valid, reason, event, reference, tenant, raw, environment) values (?,?,?,?,?,?,?,?,?)",
		                   (time.time(), ip, int(valid), reason, event, reference, tenant, raw, environment))

	def mark_forwarded(self, event_id: int, ok: bool, error: str = ""):
		self._write("update events set forwarded = ?, forward_error = ? where id = ?", (1 if ok else 0, error[:300], event_id))

	def pending_forwards(self, limit=100):
		return self.query("select * from events where valid = 1 and tenant != '' and forwarded = 0 order by id limit ?", (limit,))

	def unrouted(self, limit=100):
		return self.query("select id, received_at, environment, event, reference, reason from events where valid = 1 and tenant = '' and reason != 'self-test' "
		                  "order by id desc limit ?", (limit,))

	# -- self-tests (the "Test Paystack" button, spec 6 phase 3b) --------------------------------------------------
	SELF_TEST_SECONDS = 120

	def open_self_test(self, nonce: str, tenant: str, environment: str):
		self._write("insert into self_tests values (?,?,?,?)", (nonce, tenant, environment, time.time()))

	def open_self_tests(self, now: float | None = None) -> dict:
		"""{nonce: row} of self-tests issued in the last 2 minutes and not yet used."""
		since = (now or time.time()) - self.SELF_TEST_SECONDS
		rows = self.query("select t.* from self_tests t left join self_test_results r on r.nonce = t.nonce "
		                  "where t.created_at >= ? and r.nonce is null", (since,))
		return {r["nonce"]: r for r in rows}

	def add_self_test_result(self, nonce: str, result: dict) -> bool:
		"""Once per nonce: a second use is refused (False)."""
		try:
			self._write("insert into self_test_results (nonce, at, result) values (?,?,?)", (nonce, time.time(), dumps(result)))
			return True
		except sqlite3.IntegrityError:
			return False

	def self_test_result(self, nonce: str) -> dict | None:
		rows = self.query("select result from self_test_results where nonce = ?", (nonce,))
		return json.loads(rows[0]["result"]) if rows else None

	# -- shares ---------------------------------------------------------------------------------------------------
	def record_shares(self, tenant: str, data: dict, environment: str = "test") -> dict | None:
		"""Both shares of a successful transaction, from Paystack's fees_split (or, without a split, all to the estate).
		Recorded once per reference."""
		ref = str(data.get("reference") or "")
		if not ref or str(data.get("status") or "").lower() != "success":
			return None
		if self.query("select 1 from shares where reference = ?", (ref,)):
			return self.share(ref)
		amount = int(data.get("amount") or 0)
		fee = int(data.get("fees") or 0)
		split = data.get("fees_split") if isinstance(data.get("fees_split"), dict) else None
		if split:
			flex = int(split.get("integration") or 0)
			estate = int(split.get("subaccount") or 0)
			fee = int(split.get("paystack") if split.get("paystack") is not None else fee)
		else:
			flex, estate = 0, amount - fee
		sub = data.get("subaccount") if isinstance(data.get("subaccount"), dict) else {}
		meta = data.get("metadata") if isinstance(data.get("metadata"), dict) else {}
		note = "split skipped (no subaccount, test)" if meta.get("estavo_split") == "skipped" and not sub.get("subaccount_code") else ""
		self._write("insert into shares (reference, tenant, txn_id, currency, amount, paystack_fee, flexsource_share, estate_share, "
		            "subaccount, paid_at, recorded_at, note, environment) values (?,?,?,?,?,?,?,?,?,?,?,?,?)",
		            (ref, tenant, str(data.get("id") or ""), str(data.get("currency") or ""), amount, fee, flex, estate,
		             sub.get("subaccount_code") or "", str(data.get("paid_at") or ""), time.time(), note, environment))
		return self.share(ref)

	def share(self, reference: str) -> dict | None:
		rows = self.query("select * from shares where reference = ?", (reference,))
		return rows[0] if rows else None

	def totals(self, tenant: str | None = None, since: float = 0, environment: str | None = None) -> dict:
		where, args = "where recorded_at >= ?", [since]
		if tenant:
			where += " and tenant = ?"
			args.append(tenant)
		if environment:
			where += " and environment = ?"
			args.append(environment)
		r = self.query(f"""select count(*) n, coalesce(sum(amount),0) gross, coalesce(sum(paystack_fee),0) paystack,
			coalesce(sum(flexsource_share),0) flexsource, coalesce(sum(estate_share),0) estate from shares {where}""", args)[0]
		return r

	# -- subaccounts and DVAs -------------------------------------------------------------------------------------
	def set_subaccount(self, tenant: str, code: str, verified: bool, by: str = "", environment: str = "test"):
		self._write("insert into subaccounts (tenant, code, verified, at, by, environment) values (?,?,?,?,?,?)",
		            (tenant, code, int(verified), time.time(), by, environment))

	def subaccount(self, tenant: str, environment: str = "test") -> dict | None:
		"""The tenant's current subaccount in that Paystack environment (test and live ones are separate objects)."""
		rows = self.query("select * from subaccounts where tenant = ? and environment = ? order by id desc limit 1", (tenant, environment))
		return rows[0] if rows else None

	def add_dva(self, account_number: str, tenant: str, customer_code: str, customer: str, bank: str, paystack_id="", preferred_bank="",
	            environment="test"):
		self._write("insert into dvas (account_number, tenant, customer_code, customer, bank, at, paystack_id, preferred_bank, environment) "
		            "values (?,?,?,?,?,?,?,?,?)", (str(account_number), tenant, customer_code, customer, bank, time.time(),
		                                          str(paystack_id or ""), preferred_bank or "", environment))

	def set_dva_state(self, account_number: str, tenant: str, state: str, reason: str = ""):
		"""active | deactivated | replaced (re-assigned with a new number): every change kept."""
		self._write("insert into dva_states (account_number, tenant, state, reason, at) values (?,?,?,?,?)",
		            (str(account_number), tenant, state, reason, time.time()))

	def dva_state(self, account_number: str) -> str:
		rows = self.query("select state from dva_states where account_number = ? order by id desc limit 1", (str(account_number),))
		return rows[0]["state"] if rows else "active"

	def dvas_of(self, tenant: str, environment: str = "test") -> list:
		rows = self.query("select * from dvas where tenant = ? and environment = ? order by at", (tenant, environment))
		return [dict(r, state=self.dva_state(r["account_number"])) for r in rows]

	def dva(self, account_number: str, environment: str = "test") -> dict | None:
		rows = self.query("select * from dvas where account_number = ? and environment = ?", (str(account_number), environment))
		return rows[0] if rows else None

	def dva_by_customer(self, customer_code: str, environment: str = "test") -> dict | None:
		rows = self.query("select * from dvas where customer_code = ? and environment = ? limit 1", (customer_code, environment))
		return rows[0] if rows else None

	def add_refund(self, tenant, reference, amount, status, by="", environment="test"):
		return self._write("insert into refunds (tenant, reference, amount, status, at, by, environment) values (?,?,?,?,?,?,?)",
		                   (tenant, reference, amount, status, time.time(), by, environment))


def dumps(obj) -> str:
	return json.dumps(obj, separators=(",", ":"), default=str)
