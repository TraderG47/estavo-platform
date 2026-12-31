"""The feature declarations (spec 8.3), without Frappe, so the ops host (ops/features.py) reads the same list.

Each feature: a description, the release it came in, whether it is a service (an estate switch within the grant,
8.1), and an optional `on_enable` hook, and an optional `blocked` reason (the feature cannot be granted while it is there) (dotted path, idempotent one-off set-up run when it is granted)."""

FEATURES = {
	"access_codes": {"description": "Access codes, gate, guard keys and check-in notices", "release": "phase-5r", "service": True},
	"garbage_collection": {"description": "The pass-through garbage collection fee", "release": "phase-5", "service": True},
	"levies": {"description": "Levy runs", "release": "phase-5", "service": True},
	"fines": {"description": "Infractions and fines", "release": "phase-5r", "service": True},
	"move_out": {"description": "The move-out workflow", "release": "phase-5r", "service": True},
	"ownership_change": {"description": "The change-of-ownership workflow", "release": "phase-5", "service": True},
	"short_let": {"description": "Short-let units", "release": "phase-5", "service": True},
	"isp_netavo": {"description": "ISP integration (NETAVO): link units to internet services, see status, place your own holds", "release": "netavo-r1", "service": True,
	                "blocked": "NETAVO release 1b (webhooks, resident notices, terminate as an Approval Request) is not merged yet: release 1 is assigned to no client until it is"},
	"rentals": {"description": "The Rent module: owners, leases, rent schedules and statements", "release": "rent-R1", "service": True},
}

# Granted explicitly at provisioning, and all a tenant keeps when its document is missing or invalid.
BASE = {
	"estate": frozenset({"access_codes", "garbage_collection", "levies", "fines", "move_out", "ownership_change", "short_let"}),
	"rental": frozenset({"levies", "rentals"}),
}
