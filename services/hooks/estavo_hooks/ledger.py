"""The platform ledger (spec 4.1): estavo-hooks' own append-only store, never a tenant site. Raw events, both shares of
every payment, the subaccount and DVA maps. Rows are only ever inserted; triggers refuse UPDATE and DELETE except the
forwarding state of an event."""

import contextlib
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
create table if not exists wallet_entries (
	id integer primary key, at real not null, client text not null, environment text not null, kind text not null,
	category text not null, amount integer not null, reference text not null default '', reason text not null default '',
	by text not null default '');
create unique index if not exists wallet_entries_ref on wallet_entries (client, environment, category, reference) where reference != '';
create trigger if not exists wallet_entries_no_update before update on wallet_entries begin select raise(abort, 'append-only'); end;
create trigger if not exists wallet_entries_no_delete before delete on wallet_entries begin select raise(abort, 'append-only'); end;
create table if not exists topups (
	reference text primary key, client text not null, environment text not null, net integer not null, gross integer not null,
	bearer text not null, created_at real not null);
create trigger if not exists topups_no_update before update on topups begin select raise(abort, 'append-only'); end;
create trigger if not exists topups_no_delete before delete on topups begin select raise(abort, 'append-only'); end;
create table if not exists unit_reports (
	id integer primary key, at real not null, client text not null, environment text not null, period text not null,
	count_on_first integer not null, peak integer not null, licensed_units integer not null, above_months integer not null default 0);
create trigger if not exists unit_reports_no_update before update on unit_reports begin select raise(abort, 'append-only'); end;
create trigger if not exists unit_reports_no_delete before delete on unit_reports begin select raise(abort, 'append-only'); end;
create table if not exists platform_settings (
	id integer primary key, key text not null, value text not null, effective_from text not null, at real not null, by text not null, reason text not null);
create trigger if not exists platform_settings_no_update before update on platform_settings begin select raise(abort, 'append-only'); end;
create trigger if not exists platform_settings_no_delete before delete on platform_settings begin select raise(abort, 'append-only'); end;
create table if not exists receipts (
	entry_id integer primary key, number text not null unique, year integer not null, serial integer not null, client text not null,
	environment text not null, issued_at real not null, snapshot text not null);
create trigger if not exists receipts_no_update before update on receipts begin select raise(abort, 'append-only'); end;
create trigger if not exists receipts_no_delete before delete on receipts begin select raise(abort, 'append-only'); end;
create table if not exists renewal_invoices (
	id integer primary key, client text not null, environment text not null, kind text not null, covers_from text not null,
	number text not null unique, issued_at real not null, snapshot text not null, unique (client, environment, kind, covers_from));
create trigger if not exists renewal_invoices_no_update before update on renewal_invoices begin select raise(abort, 'append-only'); end;
create trigger if not exists renewal_invoices_no_delete before delete on renewal_invoices begin select raise(abort, 'append-only'); end;
create table if not exists invoice_payments (
	id integer primary key, number text not null unique, amount integer not null, reference text not null, at real not null, by text not null);
create trigger if not exists invoice_payments_no_update before update on invoice_payments begin select raise(abort, 'append-only'); end;
create trigger if not exists invoice_payments_no_delete before delete on invoice_payments begin select raise(abort, 'append-only'); end;
create table if not exists invoice_pay_attempts (
	reference text primary key, number text not null, client text not null, environment text not null, gross integer not null, created_at real not null);
create trigger if not exists invoice_pay_attempts_no_update before update on invoice_pay_attempts begin select raise(abort, 'append-only'); end;
create trigger if not exists invoice_pay_attempts_no_delete before delete on invoice_pay_attempts begin select raise(abort, 'append-only'); end;
create table if not exists renewal_requests (
	number text primary key, client text not null, environment text not null, kind text not null, covers_from text not null, covers_to text not null, at real not null);
create table if not exists renewal_done (number text primary key, serial text not null, at real not null, by text not null);
create table if not exists invoice_reminders (number text not null, stage text not null, at real not null, primary key (number, stage));
create trigger if not exists renewal_requests_no_update before update on renewal_requests begin select raise(abort, 'append-only'); end;
create trigger if not exists renewal_requests_no_delete before delete on renewal_requests begin select raise(abort, 'append-only'); end;
create trigger if not exists renewal_done_no_update before update on renewal_done begin select raise(abort, 'append-only'); end;
create trigger if not exists renewal_done_no_delete before delete on renewal_done begin select raise(abort, 'append-only'); end;
create trigger if not exists invoice_reminders_no_update before update on invoice_reminders begin select raise(abort, 'append-only'); end;
create trigger if not exists invoice_reminders_no_delete before delete on invoice_reminders begin select raise(abort, 'append-only'); end;
create table if not exists statements (
	client text not null, environment text not null, period text not null, issued_at real not null, invoice_number text,
	snapshot text not null, primary key (client, environment, period));
create trigger if not exists statements_no_update before update on statements begin select raise(abort, 'append-only'); end;
create trigger if not exists statements_no_delete before delete on statements begin select raise(abort, 'append-only'); end;
create table if not exists invoice_numbers (
	seq integer primary key autoincrement, year integer not null, serial integer not null, number text not null unique,
	client text not null, environment text not null, period text not null, at real not null, unique (client, environment, period));
create trigger if not exists invoice_numbers_no_update before update on invoice_numbers begin select raise(abort, 'append-only'); end;
create trigger if not exists invoice_numbers_no_delete before delete on invoice_numbers begin select raise(abort, 'append-only'); end;
create table if not exists number_floors (
	id integer primary key, kind text not null, year integer not null, floor integer not null, at real not null, by text not null, reason text not null);
create trigger if not exists number_floors_no_update before update on number_floors begin select raise(abort, 'append-only'); end;
create trigger if not exists number_floors_no_delete before delete on number_floors begin select raise(abort, 'append-only'); end;
create table if not exists topup_requests (
	client text not null, environment text not null, period text not null, gap integer not null, at real not null,
	primary key (client, environment, period));
create trigger if not exists topup_requests_no_update before update on topup_requests begin select raise(abort, 'append-only'); end;
create trigger if not exists topup_requests_no_delete before delete on topup_requests begin select raise(abort, 'append-only'); end;
create table if not exists sweeps (
	reference text primary key, client text not null, environment text not null, amount integer not null, payment integer not null,
	split_code text not null, split_id text, created_at real not null);
create table if not exists sweep_outcomes (
	reference text primary key, state text not null, credited integer not null default 0, at real not null);
create trigger if not exists sweeps_no_update before update on sweeps begin select raise(abort, 'append-only'); end;
create trigger if not exists sweeps_no_delete before delete on sweeps begin select raise(abort, 'append-only'); end;
create trigger if not exists sweep_outcomes_no_update before update on sweep_outcomes begin select raise(abort, 'append-only'); end;
create trigger if not exists sweep_outcomes_no_delete before delete on sweep_outcomes begin select raise(abort, 'append-only'); end;
create table if not exists alerts (
	id integer primary key, at real not null, kind text not null, tenant text, environment text, reference text, detail text);
create table if not exists alert_acks (
	id integer primary key, alert_id integer not null unique, at real not null, by text, note text);
create trigger if not exists alerts_no_update before update on alerts begin select raise(abort, 'append-only'); end;
create trigger if not exists alerts_no_delete before delete on alerts begin select raise(abort, 'append-only'); end;
create trigger if not exists alert_acks_no_update before update on alert_acks begin select raise(abort, 'append-only'); end;
create trigger if not exists alert_acks_no_delete before delete on alert_acks begin select raise(abort, 'append-only'); end;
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
create table if not exists wa_usage (
	tenant text not null, environment text not null, wamid text not null, day text not null, category text not null, billable integer not null,
	pricing_type text, at real not null, primary key (tenant, wamid));
create trigger if not exists wa_usage_no_update before update on wa_usage begin select raise(abort, 'append-only'); end;
create trigger if not exists wa_usage_no_delete before delete on wa_usage begin select raise(abort, 'append-only'); end;
create table if not exists wa_events (
	id integer primary key, received_at real not null, ip text, valid integer not null, reason text, raw text,
	signature text, tenants text, platform text, dropped text);
create table if not exists wa_forwards (
	event integer not null, tenant text not null, forwarded integer not null default 0, error text, at real,
	primary key (event, tenant));
create trigger if not exists wa_events_no_update before update on wa_events begin select raise(abort, 'append-only'); end;
create trigger if not exists wa_events_no_delete before delete on wa_events begin select raise(abort, 'append-only'); end;
create trigger if not exists wa_forwards_no_delete before delete on wa_forwards begin select raise(abort, 'append-only'); end;
create trigger if not exists shares_no_update before update on shares begin select raise(abort, 'append-only'); end;
create trigger if not exists shares_no_delete before delete on shares begin select raise(abort, 'append-only'); end;
create table if not exists netavo_events (
	event_id text primary key, received_at real not null, connection text not null, tenant text not null, event text, raw text not null,
	replay text, forwarded integer not null default 0, error text, at real);
create table if not exists netavo_rejects (id integer primary key, at real not null, connection text, ip text, reason text);
create trigger if not exists netavo_events_only_forwarding before update on netavo_events
	when new.raw is not old.raw or new.event_id is not old.event_id or new.tenant is not old.tenant begin select raise(abort, 'append-only'); end;
create trigger if not exists netavo_rejects_no_update before update on netavo_rejects begin select raise(abort, 'append-only'); end;
create trigger if not exists netavo_rejects_no_delete before delete on netavo_rejects begin select raise(abort, 'append-only'); end;
create table if not exists building_payees (
	id integer primary key, tenant text not null, building text not null, environment text not null, code text not null,
	verified integer not null, status text not null default 'active', bank_code text not null, account_number text not null,
	account_name text not null, reason text not null default '', by text not null default '', at real not null);
create table if not exists rent_payments (
	reference text primary key, tenant text not null, environment text not null, building text not null, code text not null, at real not null);
create trigger if not exists rent_payments_no_update before update on rent_payments begin select raise(abort, 'append-only'); end;
create trigger if not exists rent_payments_no_delete before delete on rent_payments begin select raise(abort, 'append-only'); end;
create index if not exists building_payees_by_building on building_payees (tenant, building, environment, id);
create trigger if not exists building_payees_no_update before update on building_payees begin select raise(abort, 'append-only'); end;
create trigger if not exists building_payees_no_delete before delete on building_payees begin select raise(abort, 'append-only'); end;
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
		with self._use() as c:
			c.executescript(SCHEMA)
			added = [("shares", "note text")] + [(t, "environment text not null default 'test'")  # phase 3b: test and live apart
			         for t in ("events", "shares", "subaccounts", "dvas", "refunds")]
			added += [("subaccounts", "status text not null default 'active'"), ("subaccounts", "bank_code text"),  # phase 3e: each row is a
			          ("subaccounts", "account_number text"), ("subaccounts", "account_name text"), ("subaccounts", "reason text")]  # full state
			for table, column in added:  # columns added after the first deployment (every existing row was made on test keys)
				if column.split()[0] not in {r["name"] for r in c.execute(f"pragma table_info({table})")}:
					c.execute(f"alter table {table} add column {column}")

	@contextlib.contextmanager
	def _use(self):
		"""A connection for one operation, closed afterwards (each holds three files in WAL mode; the garbage collector is too late)."""
		c = self._conn()
		try:
			yield c
		finally:
			c.close()

	def _conn(self):
		c = sqlite3.connect(self.path, timeout=30, isolation_level=None)
		c.row_factory = sqlite3.Row
		c.execute("pragma journal_mode=wal")
		c.execute("pragma synchronous=normal")  # WAL + normal: durable at checkpoints, far fewer fsyncs on a busy disk
		return c

	def _write(self, sql, args=()):
		with self._lock, self._use() as c:
			return c.execute(sql, args).lastrowid

	def query(self, sql, args=()):
		with self._use() as c:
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

	# -- WhatsApp events (spec 5) ------------------------------------------------------------------------------------
	def add_wa_event(self, *, ip, valid, reason="", raw=None, signature="", tenants=(), platform=(), dropped=()) -> int:
		with self._lock, self._conn() as c:
			c.execute("begin")
			event = c.execute("insert into wa_events (received_at, ip, valid, reason, raw, signature, tenants, platform, dropped) "
				"values (?,?,?,?,?,?,?,?,?)", (time.time(), ip, int(valid), reason, raw, signature, dumps(list(tenants)),
				dumps(list(platform)), dumps(list(dropped)))).lastrowid
			for tid in tenants:
				c.execute("insert into wa_forwards (event, tenant) values (?, ?)", (event, tid))
			c.execute("commit")
			return event

	def mark_wa_forwarded(self, event: int, tenant: str, ok: bool, error: str = ""):
		self._write("update wa_forwards set forwarded = ?, error = ?, at = ? where event = ? and tenant = ?",
			(1 if ok else 0, error[:300], time.time(), event, tenant))

	def pending_wa_forwards(self, limit=100):
		return self.query("select f.event, f.tenant, e.raw, e.signature from wa_forwards f join wa_events e on e.id = f.event "
			"where f.forwarded = 0 order by f.event limit ?", (limit,))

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
		group = (data.get("split") or {}).get("shares") if isinstance(data.get("split"), dict) else None
		if isinstance(group, dict):  # a per-payment split group (the sweep): what each party nets, after its share of the fee
			flex = int(group.get("integration") or 0)
			estate = sum(int(s.get("amount") or 0) for s in group.get("subaccounts") or [])
			fee = int(group.get("paystack") if group.get("paystack") is not None else fee)
		elif split:
			flex = int(split.get("integration") or 0)
			estate = int(split.get("subaccount") or 0)
			fee = int(split.get("paystack") if split.get("paystack") is not None else fee)
		else:
			flex, estate = 0, amount - fee
		sub = data.get("subaccount") if isinstance(data.get("subaccount"), dict) else {}
		if not sub.get("subaccount_code") and isinstance(group, dict) and group.get("subaccounts"):
			sub = {"subaccount_code": (group["subaccounts"][0] or {}).get("subaccount_code")}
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
	def set_subaccount(self, tenant: str, code: str, verified: bool, by: str = "", environment: str = "test", status: str = "active",
	                   bank_code: str = "", account_number: str = "", account_name: str = "", reason: str = ""):
		"""Append a configuration state (the table is append-only: the latest row is current, all of them are the history)."""
		self._write("insert into subaccounts (tenant, code, verified, at, by, environment, status, bank_code, account_number, account_name, reason) "
		            "values (?,?,?,?,?,?,?,?,?,?,?)",
		            (tenant, code, int(verified), time.time(), by, environment, status, bank_code, account_number, account_name, reason))

	def change_subaccount(self, tenant: str, environment: str, by: str, reason: str, **changes):
		"""A new state that carries over everything of the current one except `changes` (verified, status, code ...)."""
		cur = self.subaccount(tenant, environment)
		if not cur:
			raise ValueError("no subaccount to change")
		keep = {k: cur[k] for k in ("code", "verified", "status", "bank_code", "account_number", "account_name")}
		keep.update(changes)
		self.set_subaccount(tenant, keep["code"], bool(keep["verified"]), by, environment, keep["status"], keep["bank_code"] or "",
		                    keep["account_number"] or "", keep["account_name"] or "", reason)

	def subaccount_history(self, tenant: str, environment: str | None = None) -> list:
		where, args = "where tenant = ?", [tenant]
		if environment:
			where += " and environment = ?"
			args.append(environment)
		return self.query(f"select id, at, by, environment, code, verified, status, bank_code, account_name, account_number, reason from subaccounts {where} order by id", args)

	# -- the licence credit (licence wallet spec section 3): an append-only ledger per client and environment ----------------
	def add_wallet_entry(self, client: str, environment: str, kind: str, category: str, amount: int, reference: str = "",
	                     reason: str = "", by: str = "", at: float | None = None) -> tuple:
		"""(entry, created). With a reference, posting the same (client, environment, category, reference) again returns the first entry
		and changes nothing: a replayed webhook or a rerun job never doubles a debit or a credit."""
		with self._lock, self._use() as c:
			cur = c.execute("insert or ignore into wallet_entries (at, client, environment, kind, category, amount, reference, reason, by) "
			                "values (?,?,?,?,?,?,?,?,?)", (at if at is not None else time.time(), client, environment, kind, category, int(amount), reference or "", reason or "", by or ""))
			created = cur.rowcount == 1
			row = c.execute("select * from wallet_entries where client = ? and environment = ? and category = ? and reference = ? "
			                "order by id limit 1" if reference else "select * from wallet_entries where id = ?",
			                (client, environment, category, reference) if reference else (cur.lastrowid,)).fetchone()
			return dict(row), created

	def wallet_balance(self, client: str, environment: str) -> int:
		rows = self.query("select coalesce(sum(case kind when 'credit' then amount else -amount end), 0) as b from wallet_entries "
		                  "where client = ? and environment = ?", (client, environment))
		return int(rows[0]["b"])

	def wallet_entries(self, client: str, environment: str, limit: int = 50, category: str | None = None) -> list:
		where, args = "where client = ? and environment = ?", [client, environment]
		if category:
			where += " and category = ?"
			args.append(category)
		return self.query(f"select * from wallet_entries {where} order by id desc limit ?", (*args, limit))

	def wallet_total(self, client: str, environment: str, kind: str, category: str) -> int:
		rows = self.query("select coalesce(sum(amount), 0) as t from wallet_entries where client = ? and environment = ? and kind = ? and category = ?",
		                  (client, environment, kind, category))
		return int(rows[0]["t"])

	# -- online top-ups of the licence credit: Flexsource's own money, paid to the main account with no client split ----------
	def add_topup(self, reference: str, client: str, environment: str, net: int, gross: int, bearer: str):
		self._write("insert or ignore into topups (reference, client, environment, net, gross, bearer, created_at) values (?,?,?,?,?,?,?)",
		            (reference, client, environment, int(net), int(gross), bearer, time.time()))

	def topup(self, reference: str) -> dict | None:
		rows = self.query("select * from topups where reference = ?", (reference,))
		return rows[0] if rows else None

	# -- Flexsource's platform settings (VAT and its tax number): dated and append-only, so the history is the audit trail -----------
	def add_platform_setting(self, key: str, value: str, effective_from: str, by: str, reason: str) -> int:
		return self._write("insert into platform_settings (key, value, effective_from, at, by, reason) values (?,?,?,?,?,?)",
		                   (key, value, effective_from, time.time(), by, reason))

	def platform_setting_rows(self, key: str | None = None) -> list:
		return self.query("select * from platform_settings " + ("where key = ? " if key else "") + "order by id", (key,) if key else ())

	def platform_setting_at(self, key: str, day: str) -> str | None:
		"""The value in force on a day (YYYY-MM-DD): the newest row dated on or before it, the later entry winning a tie."""
		rows = self.query("select value from platform_settings where key = ? and effective_from <= ? order by effective_from desc, id desc limit 1", (key, day))
		return rows[0]["value"] if rows else None

	def platform_setting_row_at(self, key: str, day: str) -> dict | None:
		"""The row in force on a day (its value and the day it applies from)."""
		rows = self.query("select * from platform_settings where key = ? and effective_from <= ? order by effective_from desc, id desc limit 1", (key, day))
		return rows[0] if rows else None

	# -- WhatsApp usage (licence wallet spec section 6): one row per message Meta priced, from the status events, once per message id ---------
	def add_wa_usage(self, tenant: str, environment: str, wamid: str, day: str, category: str, billable: bool, pricing_type: str = "") -> bool:
		"""Record a priced message once (Meta repeats pricing on sent, delivered and read). True when it was new."""
		if self.query("select 1 from wa_usage where tenant = ? and wamid = ?", (tenant, wamid)):
			return False
		self._write("insert or ignore into wa_usage (tenant, environment, wamid, day, category, billable, pricing_type, at) values (?,?,?,?,?,?,?,?)",
		            (tenant, environment, wamid, day, category, 1 if billable else 0, pricing_type, time.time()))
		return True

	def wa_usage_month(self, tenant: str, environment: str, period: str) -> list:
		"""[{day, category, billable, n}] for a month YYYY-MM, oldest day first."""
		return self.query("select day, category, billable, count(*) as n from wa_usage where tenant = ? and environment = ? and day like ? "
		                  "group by day, category, billable order by day, category", (tenant, environment, period + "-%"))

	# -- NETAVO events (spec netavo section 7): deduplicated on event_id, forwarded to the tenant's site ---------------------------------------
	def add_netavo_event(self, *, event_id: str, connection: str, tenant: str, event: str, raw: str, replay: str = "") -> bool:
		"""True when the event is new; False when this event_id was already stored (a retry or a replay: acknowledged, never acted on twice)."""
		with self._lock, self._use() as c:
			return c.execute("insert or ignore into netavo_events (event_id, received_at, connection, tenant, event, raw, replay) values (?,?,?,?,?,?,?)",
			                 (event_id, time.time(), connection, tenant, event, raw, replay)).rowcount == 1

	def mark_netavo_forwarded(self, event_id: str, ok: bool, error: str = ""):
		self._write("update netavo_events set forwarded = ?, error = ?, at = ? where event_id = ?", (1 if ok else 0, error[:300], time.time(), event_id))

	def pending_netavo_forwards(self, limit=100):
		return self.query("select * from netavo_events where forwarded = 0 order by received_at limit ?", (limit,))

	def add_netavo_reject(self, connection: str, ip: str, reason: str) -> int:
		return self._write("insert into netavo_rejects (at, connection, ip, reason) values (?,?,?,?)", (time.time(), connection[:80], ip, reason))

	def netavo_rejects_since(self, connection: str, seconds: int = 3600) -> int:
		return self.query("select count(*) as n from netavo_rejects where connection = ? and at >= ?", (connection[:80], time.time() - seconds))[0]["n"]

	def last_netavo_event(self, connection: str):
		rows = self.query("select max(received_at) as t from netavo_events where connection = ?", (connection,))
		return rows[0]["t"] if rows else None

	def prune_netavo(self, days: int = 30) -> int:
		"""Forwarded events older than NETAVO's own retention (30 days) are dropped: the deduplication window matches theirs."""
		with self._lock, self._use() as c:
			return c.execute("delete from netavo_events where forwarded = 1 and received_at < ?", (time.time() - days * 86400,)).rowcount

	def alert_once(self, kind: str, tenant: str, environment: str, reference: str, detail: str) -> bool:
		"""An alert for something that persists (a held invoice), raised once however often the job looks again."""
		if self.query("select 1 from alerts where kind = ? and tenant = ? and environment = ? and reference = ?", (kind, tenant, environment, reference)):
			return False
		self.add_alert(kind, tenant, environment, reference, detail)
		return True

	# -- numbers are never reused, even after a restore (runbook section 6) -----------------------------------------------------------
	@staticmethod
	def _next_serial(c, table: str, kind: str, year: int) -> int:
		"""The next serial of a numbered series: one past the highest issued, or past the floor set after a restore if that is higher. A
		restored ledger can be older than what clients were already sent; the floor keeps those numbers from being issued twice."""
		top = c.execute(f"select coalesce(max(serial), 0) from {table} where year = ?", (year,)).fetchone()[0]
		floor = c.execute("select coalesce(max(floor), 0) from number_floors where kind = ? and year = ?", (kind, year)).fetchone()[0]
		return max(top, floor) + 1

	def set_number_floor(self, kind: str, year: int, floor: int, by: str, reason: str) -> int:
		"""Record that numbers up to `floor` of this series (FLX or RCT) were issued outside this ledger: the next one is above it."""
		if kind not in ("FLX", "RCT") or not 2000 <= year <= 2200 or floor < 0 or len((reason or "").strip()) < 3:
			raise ValueError("a floor needs the series (FLX or RCT), a year, a number and a reason")
		return self._write("insert into number_floors (kind, year, floor, at, by, reason) values (?,?,?,?,?,?)", (kind, year, floor, time.time(), by, reason.strip()))

	def number_floors(self) -> list:
		return self.query("select kind, year, floor, at, by, reason from number_floors order by id")

	def highest_numbers(self) -> dict:
		"""The highest issued serial of each series and year, from the ledger itself (what a restore must stay above)."""
		out = {}
		for kind, table in (("FLX", "invoice_numbers"), ("RCT", "receipts")):
			for r in self.query(f"select year, max(serial) as top from {table} group by year"):
				out[f"{kind}-{r['year']}"] = int(r["top"])
		return out

	# -- receipts for licence credit: one per top-up payment (not a tax invoice), numbered RCT-<year>-<serial> ---------------------------
	def topups_without_receipt(self, client: str, environment: str) -> list:
		return self.query("select * from wallet_entries e where client = ? and environment = ? and kind = 'credit' and category = 'topup' "
		                  "and not exists (select 1 from receipts r where r.entry_id = e.id) order by id", (client, environment))

	def balance_through(self, client: str, environment: str, entry_id: int) -> int:
		rows = self.query("select coalesce(sum(case kind when 'credit' then amount else -amount end), 0) as b from wallet_entries "
		                  "where client = ? and environment = ? and id <= ?", (client, environment, entry_id))
		return int(rows[0]["b"])

	def issue_receipt(self, entry_id: int, client: str, environment: str, snapshot: dict, year: int) -> tuple:
		with self._lock, self._use() as c:
			row = c.execute("select * from receipts where entry_id = ?", (entry_id,)).fetchone()
			if row:
				return dict(row), False
			serial = self._next_serial(c, "receipts", "RCT", year)
			number = f"RCT-{year}-{serial:06d}"
			c.execute("insert into receipts (entry_id, number, year, serial, client, environment, issued_at, snapshot) values (?,?,?,?,?,?,?,?)",
			          (entry_id, number, year, serial, client, environment, time.time(), json.dumps({**snapshot, "number": number})))
			return dict(c.execute("select * from receipts where entry_id = ?", (entry_id,)).fetchone()), True

	def receipts(self, client: str, environment: str) -> list:
		return self.query("select entry_id, number, issued_at, snapshot from receipts where client = ? and environment = ? order by year desc, serial desc", (client, environment))

	def receipt(self, client: str, environment: str, number: str) -> dict | None:
		rows = self.query("select * from receipts where client = ? and environment = ? and number = ?", (client, environment, number))
		return rows[0] if rows else None

	# -- renewal invoices (Annual) and maintenance invoices (Own): paid outside the credit, numbered in the same FLX-<year> sequence ------
	def issue_renewal_invoice(self, client: str, environment: str, kind: str, covers_from: str, snapshot: dict, year: int) -> tuple:
		with self._lock, self._use() as c:
			row = c.execute("select * from renewal_invoices where client = ? and environment = ? and kind = ? and covers_from = ?", (client, environment, kind, covers_from)).fetchone()
			if row:
				return dict(row), False
			serial = self._next_serial(c, "invoice_numbers", "FLX", year)
			number = f"FLX-{year}-{serial:06d}"
			c.execute("insert into invoice_numbers (year, serial, number, client, environment, period, at) values (?,?,?,?,?,?,?)",
			          (year, serial, number, client, environment, f"{kind}:{covers_from}", time.time()))
			snapshot = {**snapshot, "invoice": {**snapshot["invoice"], "number": number}}
			c.execute("insert into renewal_invoices (client, environment, kind, covers_from, number, issued_at, snapshot) values (?,?,?,?,?,?,?)",
			          (client, environment, kind, covers_from, number, time.time(), json.dumps(snapshot)))
			return dict(c.execute("select * from renewal_invoices where number = ?", (number,)).fetchone()), True

	def renewal_invoices(self, client: str, environment: str) -> list:
		return self.query("select r.id, r.number, r.kind, r.covers_from, r.issued_at, r.snapshot, p.reference as paid_reference, p.at as paid_at "
		                  "from renewal_invoices r left join invoice_payments p on p.number = r.number where r.client = ? and r.environment = ? order by r.id desc", (client, environment))

	def renewal_invoice(self, client: str, environment: str, number: str) -> dict | None:
		rows = self.query("select * from renewal_invoices where client = ? and environment = ? and number = ?", (client, environment, number))
		return rows[0] if rows else None

	def renewal_invoice_by_number(self, number: str) -> dict | None:
		rows = self.query("select * from renewal_invoices where number = ?", (number,))
		return rows[0] if rows else None

	def record_invoice_payment(self, number: str, amount: int, reference: str, by: str) -> bool:
		with self._lock, self._use() as c:
			return c.execute("insert or ignore into invoice_payments (number, amount, reference, at, by) values (?,?,?,?,?)", (number, int(amount), reference, time.time(), by)).rowcount == 1

	def add_invoice_attempt(self, reference: str, number: str, client: str, environment: str, gross: int):
		self._write("insert or ignore into invoice_pay_attempts (reference, number, client, environment, gross, created_at) values (?,?,?,?,?,?)",
		            (reference, number, client, environment, int(gross), time.time()))

	def invoice_attempt(self, reference: str) -> dict | None:
		rows = self.query("select * from invoice_pay_attempts where reference = ?", (reference,))
		return rows[0] if rows else None

	def invoice_payment(self, number: str) -> dict | None:
		rows = self.query("select * from invoice_payments where number = ?", (number,))
		return rows[0] if rows else None

	def add_renewal_request(self, number: str, client: str, environment: str, kind: str, covers_from: str, covers_to: str) -> bool:
		with self._lock, self._use() as c:
			return c.execute("insert or ignore into renewal_requests (number, client, environment, kind, covers_from, covers_to, at) values (?,?,?,?,?,?,?)",
			                 (number, client, environment, kind, covers_from, covers_to, time.time())).rowcount == 1

	def renewals_waiting(self) -> list:
		return self.query("select q.* from renewal_requests q where not exists (select 1 from renewal_done d where d.number = q.number) order by q.at")

	def mark_renewal_done(self, number: str, serial: str, by: str) -> bool:
		with self._lock, self._use() as c:
			return c.execute("insert or ignore into renewal_done (number, serial, at, by) values (?,?,?,?)", (number, serial, time.time(), by)).rowcount == 1

	def add_invoice_reminder(self, number: str, stage: str) -> bool:
		with self._lock, self._use() as c:
			return c.execute("insert or ignore into invoice_reminders (number, stage, at) values (?,?,?)", (number, stage, time.time())).rowcount == 1

	def invoice_reminders(self, number: str) -> list:
		return [r["stage"] for r in self.query("select stage from invoice_reminders where number = ? order by at", (number,))]

	# -- statements and VAT invoices (licence wallet spec section 7). The numbers run in one sequence per year for all of Flexsource's
	# clients and live only here, so two sites can never issue the same number ----------------------------------------------------
	def issue_statement(self, client: str, environment: str, period: str, snapshot: dict, year: int, invoice: bool) -> tuple:
		"""(row, created). The month's statement is stored once; with an invoice it takes the next number of the year inside the same
		transaction. Issuing again returns the first and changes nothing."""
		import json

		with self._lock, self._use() as c:
			row = c.execute("select * from statements where client = ? and environment = ? and period = ?", (client, environment, period)).fetchone()
			if row:
				return dict(row), False
			number = None
			if invoice:
				serial = self._next_serial(c, "invoice_numbers", "FLX", year)
				number = f"FLX-{year}-{serial:06d}"
				c.execute("insert into invoice_numbers (year, serial, number, client, environment, period, at) values (?,?,?,?,?,?,?)",
				          (year, serial, number, client, environment, period, time.time()))
				snapshot = {**snapshot, "invoice": {**snapshot["invoice"], "number": number}}
			c.execute("insert into statements (client, environment, period, issued_at, invoice_number, snapshot) values (?,?,?,?,?,?)",
			          (client, environment, period, time.time(), number, json.dumps(snapshot)))
			return dict(c.execute("select * from statements where client = ? and environment = ? and period = ?", (client, environment, period)).fetchone()), True

	def statement(self, client: str, environment: str, period: str) -> dict | None:
		rows = self.query("select * from statements where client = ? and environment = ? and period = ?", (client, environment, period))
		return rows[0] if rows else None

	def statements(self, client: str | None = None, environment: str | None = None, period: str | None = None) -> list:
		where, args = [], []
		for col, val in (("client", client), ("environment", environment), ("period", period)):
			if val:
				where.append(f"{col} = ?")
				args.append(val)
		return self.query("select client, environment, period, issued_at, invoice_number from statements "
		                  + ("where " + " and ".join(where) if where else "") + " order by period desc, client", args)

	def wallet_window(self, client: str, environment: str, start: float, end: float) -> list:
		return self.query("select * from wallet_entries where client = ? and environment = ? and at >= ? and at < ? order by id", (client, environment, start, end))

	def first_wallet_at(self, client: str, environment: str) -> float | None:
		rows = self.query("select min(at) as t from wallet_entries where client = ? and environment = ?", (client, environment))
		return rows[0]["t"]

	def wallet_balance_before(self, client: str, environment: str, at: float) -> int:
		rows = self.query("select coalesce(sum(case kind when 'credit' then amount else -amount end), 0) as b from wallet_entries "
		                  "where client = ? and environment = ? and at < ?", (client, environment, at))
		return int(rows[0]["b"])

	# -- top-up requests, one per client and month (the 20th's job) -------------------------------------------------
	def add_topup_request(self, client: str, environment: str, period: str, gap: int) -> bool:
		"""True when this is the month's first request (the site then sends the notice); the gap is the amount at that time."""
		with self._lock, self._use() as c:
			return c.execute("insert or ignore into topup_requests (client, environment, period, gap, at) values (?,?,?,?,?)",
			                 (client, environment, period, int(gap), time.time())).rowcount == 1

	def topup_request(self, client: str, environment: str) -> dict | None:
		rows = self.query("select * from topup_requests where client = ? and environment = ? order by period desc limit 1", (client, environment))
		return rows[0] if rows else None

	# -- the units a client is billed on, reported by its site (spec 2a) ------------------------------------------------
	def add_unit_report(self, client: str, environment: str, period: str, count_on_first: int, peak: int, licensed_units: int, above_months: int = 0) -> int:
		return self._write("insert into unit_reports (at, client, environment, period, count_on_first, peak, licensed_units, above_months) values (?,?,?,?,?,?,?,?)",
		                   (time.time(), client, environment, period, int(count_on_first), int(peak), int(licensed_units), int(above_months)))

	def unit_report(self, client: str, environment: str, period: str | None = None) -> dict | None:
		"""The newest report for the month (or the newest month): the peak only rises, so the latest report is the truth."""
		where, args = "where client = ? and environment = ?", [client, environment]
		if period:
			where += " and period = ?"
			args.append(period)
		rows = self.query(f"select * from unit_reports {where} order by period desc, id desc limit 1", args)
		return rows[0] if rows else None

	# -- the sweep: Flexsource's share of an online payment, pending until Paystack confirms it (spec section 5) ---------
	SWEEP_WINDOW = 3 * 3600  # a payment that has not completed in 3 hours no longer counts as on its way

	def add_sweep(self, reference: str, client: str, environment: str, amount: int, payment: int, split_code: str, split_id=""):
		self._write("insert or ignore into sweeps (reference, client, environment, amount, payment, split_code, split_id, created_at) values (?,?,?,?,?,?,?,?)",
		            (reference, client, environment, int(amount), int(payment), split_code, str(split_id or ""), time.time()))

	def sweep(self, reference: str) -> dict | None:
		rows = self.query("select s.*, o.state, o.credited from sweeps s left join sweep_outcomes o on o.reference = s.reference where s.reference = ?", (reference,))
		return rows[0] if rows else None

	def sweep_outcome(self, reference: str, state: str, credited: int = 0) -> bool:
		"""The first outcome wins (confirmed or cancelled); True when this call made it."""
		with self._lock, self._use() as c:
			return c.execute("insert or ignore into sweep_outcomes (reference, state, credited, at) values (?,?,?,?)",
			                 (reference, state, int(credited), time.time())).rowcount == 1

	def sweeps_pending_total(self, client: str, environment: str) -> int:
		rows = self.query("select coalesce(sum(s.amount), 0) as t from sweeps s where s.client = ? and s.environment = ? and s.created_at > ? "
		                  "and not exists (select 1 from sweep_outcomes o where o.reference = s.reference)", (client, environment, time.time() - self.SWEEP_WINDOW))
		return int(rows[0]["t"])

	def stale_sweeps(self) -> list:
		return self.query("select s.* from sweeps s where s.created_at <= ? and not exists (select 1 from sweep_outcomes o where o.reference = s.reference)",
		                  (time.time() - self.SWEEP_WINDOW,))

	# -- alerts: a payment whose split or environment does not match the tenant's (spec 9.5) ------------------------
	def add_alert(self, kind: str, tenant: str = "", environment: str = "", reference: str = "", detail: str = "") -> int:
		return self._write("insert into alerts (at, kind, tenant, environment, reference, detail) values (?,?,?,?,?,?)",
		                   (time.time(), kind, tenant, environment, reference, detail))

	def open_alerts(self) -> list:
		return self.query("select a.id, a.at, a.kind, a.tenant, a.environment, a.reference, a.detail from alerts a "
		                  "where not exists (select 1 from alert_acks k where k.alert_id = a.id) order by a.id")

	def ack_alert(self, alert_id: int, by: str, note: str) -> bool:
		if not self.query("select 1 from alerts where id = ?", (alert_id,)):
			return False
		self._write("insert or ignore into alert_acks (alert_id, at, by, note) values (?,?,?,?)", (alert_id, time.time(), by, note))
		return True

	def subaccount(self, tenant: str, environment: str = "test") -> dict | None:
		"""The tenant's current subaccount in that Paystack environment (test and live ones are separate objects)."""
		rows = self.query("select * from subaccounts where tenant = ? and environment = ? order by id desc limit 1", (tenant, environment))
		return rows[0] if rows else None

	# -- a rental building's payee (rentals R1b): one Paystack subaccount per building per environment; append-only, the latest row is current ------
	def add_building_payee(self, tenant: str, building: str, environment: str, code: str, verified: bool, bank_code: str, account_number: str,
	                       account_name: str, reason: str = "", by: str = "", status: str = "active"):
		self._write("insert into building_payees (tenant, building, environment, code, verified, status, bank_code, account_number, account_name, reason, by, at) "
		            "values (?,?,?,?,?,?,?,?,?,?,?,?)", (tenant, building, environment, code, int(verified), status, bank_code, account_number, account_name, reason, by, time.time()))

	def add_rent_payment(self, reference: str, tenant: str, environment: str, building: str, code: str):
		"""Which building's payee subaccount a rent payment was started with, once per reference (a later change of payee never moves a started payment)."""
		self._write("insert or ignore into rent_payments (reference, tenant, environment, building, code, at) values (?,?,?,?,?,?)", (reference, tenant, environment, building, code, time.time()))

	def rent_payment(self, reference: str) -> dict | None:
		rows = self.query("select * from rent_payments where reference = ?", (reference,))
		return rows[0] if rows else None

	def building_payee(self, tenant: str, building: str, environment: str) -> dict | None:
		rows = self.query("select * from building_payees where tenant = ? and building = ? and environment = ? order by id desc limit 1", (tenant, building, environment))
		return rows[0] if rows else None

	def building_payee_history(self, tenant: str, building: str, environment: str) -> list:
		return self.query("select id, at, by, code, verified, status, bank_code, account_name, account_number, reason from building_payees "
		                  "where tenant = ? and building = ? and environment = ? order by id", (tenant, building, environment))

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
