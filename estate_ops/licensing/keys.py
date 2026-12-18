"""The public halves of the ESTAVO licence signing keys, by key id (spec 9.1). A key is added here by hand from the
output of `ops/license.py keygen`; the private halves never leave the ops host. Rotation: add the new key, issue new
licences with it, and remove the old key only once no site's licence uses it."""

PUBLIC_KEYS: dict[str, str] = {
	"estavo-2026-1": "ChxdRBf3A5I63rxH0po3emEx31WA20Vmlinl1j3GQXU=",  # created 18 Dec 2026 on billing-main
}
