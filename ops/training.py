"""Practice (training) sites for onboarding (Gabriel, 1 Jan): a staging copy of a client with made-up data, for staff to learn on.

    ops/tenant.py training-site <tenant>                    make <tenant>-training (takes a while: a new site)
    ops/tenant.py training-reset <tenant>|--all             put it back to its reference copy (cron runs --all every night)
    ops/tenant.py training-remove <tenant> --confirm SITE   drop the site (type its full name) and remove its registry file

What the practice site is: `staging: true` (so the same made-up estate as every staging tenant, no real people), the client's
type and the same services (except the internet link), payments on Paystack TEST, no WhatsApp number, notifications off and
e-mail muted on the site, a demo licence. Right after it is made, and after every reset, `estate_ops.training.audit` checks that
nothing could reach a real person; a reference copy is taken only when that check is clean. The nightly reset restores that copy,
migrates, and checks again. Trainers are added as staff users with the usual commands (create-estate-admin, reset-link), never
with real residents' data. Never touches the client's own site."""
import datetime
import json
import pathlib
import subprocess

import registry

REPO = pathlib.Path(__file__).resolve().parents[1]
SUFFIX = "-training"
GOLDEN = "database.sql.gz"
NEVER_COPIED = ("isp_netavo",)  # the practice site never connects to a provider


def die(msg):
	raise SystemExit(msg)


def golden_dir(site: str) -> str:
	return f"sites/{site}/private/golden"


def codes_for(code: str):
	"""Prefix candidates for the practice site: the client's letters and T (or TR), each of which must relate to '<Name> Training'."""
	return [c for c in (code[:3] + "T", code[:2] + "TR", code[:1] + "TRN") if 3 <= len(c) <= 4]


def site_for(source_site: str, tid: str) -> str:
	return f"{tid}{SUFFIX}." + source_site.split(".", 1)[1]


def file_text(src: dict, today=None) -> str:
	"""The registry file of the practice site. Comments say what it is; nothing is copied from the client's file that could reach a person."""
	tid, name = src["id"], src["display_name"]
	new = tid + SUFFIX
	return "\n".join([
		f"# Practice site for {name} (made {today or datetime.date.today()}), for staff training. Made-up data, Paystack test, no WhatsApp number, notifications off.",
		"# Reset every night by ops/tenant.py training-reset --all; removed with training-remove. Never real data.",
		f"id: {new}", f"display_name: {json.dumps(name + ' Training')}", "short_code: {code}", f"tenant_type: {src['tenant_type']}",
		f"bench: {src['bench']}", "site_name: {site}", "extra_domains: []", "status: active", "staging: true", f"training_of: {tid}",
		"company:", f"  name: {json.dumps(name + ' Training')}",
		"whatsapp:                 # none: e-mail only", "  phone_number_id: null", "  waba_id: null",
		"payments:", "  provider: paystack", "  environment: test", "  allow_no_subaccount: true",
		"backup:", f"  r2_prefix: {new}", ""])


def make_file(src: dict, tenants_dir: pathlib.Path, today=None) -> dict:
	"""Write <tenant>-training.yaml. Refused when the source is itself a practice site or the file exists; a prefix that the registry
	rejects is retried with the next candidate; nothing is written if none is accepted."""
	tid = src["id"]
	if src.get("training_of"):
		raise SystemExit(f"{tid} is a practice site already: make one from the client")
	new = tid + SUFFIX
	if not registry.ID.match(new):
		raise SystemExit(f"{new!r} is not a valid tenant id (the client's id must be 22 characters or fewer)")
	path = pathlib.Path(tenants_dir) / f"{new}.yaml"
	if path.exists():
		raise SystemExit(f"{new} already exists: training-remove it first")
	site = site_for(src["site_name"], tid)
	errors = []
	for code in codes_for(src["short_code"]):
		path.write_text(file_text(src, today).replace("{code}", code).replace("{site}", site))
		try:
			registry.load(tenants_dir)
			return {"tenant": new, "site": site, "short_code": code, "file": f"ops/tenants/{new}.yaml"}
		except registry.RegistryError as e:
			errors.append(str(e))
			path.unlink()
	raise SystemExit("the registry would not accept a practice site, nothing was written:\n" + "\n".join(errors[-1:]))


def _sh(stack, *cmd):
	return stack("exec", "-T", "backend", *cmd)


def take_golden(site: str, stack, die):
	"""The reference copy: a database dump inside the site's own private folder. Only after the audit is clean."""
	d = golden_dir(site)
	_sh(stack, "bash", "-c", f"mkdir -p {d} && rm -f {d}/{GOLDEN} && bench --site {site} backup --backup-path-db {d}/{GOLDEN} && test -s {d}/{GOLDEN}")


def audit(site: str, bench_execute, die, prepare=True) -> dict:
	out = bench_execute(site, "estate_ops.training." + ("prepare" if prepare else "audit"), {})
	line = [x for x in out.splitlines() if x.startswith("{")]
	result = json.loads(line[-1]) if line else {}
	if not result.get("ok"):
		die(f"{site}: the practice-site check found something that could reach a real person: {json.dumps(result)}. Nothing was copied.")
	return result


# -- the three commands ---------------------------------------------------------------------------------------------------------------
def _t():
	import tenant as T

	return T


def training_site(src: dict, tenants_dir=None, provision=True) -> dict:
	"""Make the practice site of a client: registry file, site with made-up data, the client's services, a clean audit, the reference copy."""
	T = _t()
	tenants_dir = pathlib.Path(tenants_dir or REPO / "ops/tenants")
	made = make_file(src, tenants_dir)
	new, site = made["tenant"], made["site"]
	if not provision:
		return dict(made, next=f"COMMIT {made['file']} TO GIT NOW")
	try:
		r = subprocess.run([str(REPO / "ops/provision_tenant.sh"), new], capture_output=True, text=True)
		if r.returncode:
			die(f"provisioning {new} failed (the registry file stays; run ops/provision_tenant.sh {new} again):\n{(r.stderr or r.stdout)[-500:]}")
		import features

		grants = [k for k in features.current(src) if k not in NEVER_COPIED]
		if grants:
			features.sign(registry.load(tenants_dir)[new], grants, False, f"practice copy of {src['id']}")
			T.bench_execute(site, "estate_ops.features.after_change", {})
		T.stack("exec", "-T", "backend", "bench", "--site", site, "set-config", "mute_emails", "1", "-p")
		audit(site, T.bench_execute, die)
		take_golden(site, T.stack, die)
	except SystemExit:
		raise
	return dict(made, provisioned=True, golden=True, next=f"COMMIT {made['file']} TO GIT NOW (check_stack warns until it is committed). Point DNS and the proxy at {site} like any client site. "
	            "Add trainers with create-estate-admin (their own e-mail); never copy a client's residents here.")


def training_reset(tid: str) -> dict:
	"""Restore the reference copy, migrate, check again. The site is in maintenance mode meanwhile and is unfrozen even when something fails."""
	T = _t()
	import restore

	t = registry.load().get(tid) or die(f"unknown tenant {tid!r}")
	if not t.get("training_of"):
		die(f"{tid} is not a practice site (only <client>-training sites are reset)")
	site = t["site_name"]
	have = T.stack("exec", "-T", "backend", "bash", "-c", f"test -s {golden_dir(site)}/{GOLDEN} && echo yes || echo no", capture=True).strip()
	if have != "yes":
		die(f"{tid}: no reference copy ({golden_dir(site)}/{GOLDEN}); run training-site again")
	restore.maintenance(tid, "on")
	try:
		restore.bench_restore(site, golden_dir(site), {"db": GOLDEN, "files": None, "private": None})
		restore.migrate(site)
		subprocess.run([str(REPO / "ops/license.py"), "ensure", tid], capture_output=True, text=True)
		T.stack("exec", "-T", "backend", "bench", "--site", site, "set-config", "mute_emails", "1", "-p")
		result = audit(site, T.bench_execute, die)
	finally:
		restore.maintenance(tid, "off")
	return {"tenant": tid, "reset": True, "audit": result}


def training_reset_all() -> list:
	T = _t()
	out = []
	for tid, t in registry.load().items():
		if t.get("training_of") and t.get("bench") == T.registry_bench() and t.get("status") == "active":
			try:
				out.append(training_reset(tid))
			except SystemExit as e:
				out.append({"tenant": tid, "reset": False, "error": str(e)})
	return out


def training_remove(t: dict, confirm: str, tenants_dir=None) -> dict:
	"""Drop the practice site and its registry file. The site's full name must be typed. Only a practice site, and only when its file is in git (so history keeps it)."""
	T = _t()
	if not t.get("training_of"):
		die(f"{t['id']} is not a practice site: training-remove never touches a client")
	site = t["site_name"]
	if confirm != site:
		die(f"to remove {t['id']} type its full site name: --confirm {site}")
	path = pathlib.Path(tenants_dir or REPO / "ops/tenants") / f"{t['id']}.yaml"
	if tenants_dir is None:
		tracked = subprocess.run(["git", "-C", str(REPO), "ls-files", "--error-unmatch", str(path)], capture_output=True).returncode == 0
		if not tracked:
			die(f"{path.name} is not in git: commit it first, so history keeps it, then remove")
	T.stack("exec", "-T", "backend", "bash", "-c",
	        f'bench drop-site {site} --db-root-username root --db-root-password "$(cat /run/secrets/db_root_password)" --force --no-backup', capture=True)
	path.unlink()
	T.stack("reload-map", capture=True)
	return {"tenant": t["id"], "site_dropped": site, "file_removed": f"ops/tenants/{t['id']}.yaml", "next": "COMMIT THE DELETION. Its admin password file under secrets is kept."}
