# Access codes and household authorisation (Phase 3)

Implements `estate-ops-spec.md` section 4. Code: `estate_ops/access/`.

## Rules

| | Standard (default) | Special (reusable) |
|---|---|---|
| Who | any authorised requester | only occupants an **Estate Manager** granted `can_generate_special_codes`; Estate Manager / Estate Office staff can issue directly |
| Uses | exactly 1 | 1 to `special_code_max_uses` (12) |
| Validity | 15m / 20m / 1h / 6h / 1d, default 1h (`standard_code_validity_options`) | any, up to `special_code_max_validity_days` (10) |
| Ends | on first use or when validity ends | when all uses are spent or validity ends |

A requester needs `can_generate_codes` **and** `whatsapp_verified` **and** an
active occupancy **and** a household that is not SUSPENDED (the shared
`get_customer_account_status`). No daily cap. Codes are 6 digits, unique among
Active codes.

Bounds are enforced twice: in the WhatsApp parsing and in `AccessCode.validate`
(so desk-created codes obey them too).

## WhatsApp commands

Shown in `HELP` only to senders who are eligible for them.

| Command | Who | Example |
|---|---|---|
| `CODE <visitor> [15m\|20m\|1h\|6h\|1d]` | any authorised requester | `CODE John Smith 6h` |
| `SPECIAL <visitor> <uses> <validity>` | special-right holders | `SPECIAL Plumbers 4 3d` |
| `CODES` | any authorised requester | lists active codes, time left, uses left |
| `ADD <phone> <name>` | primary occupant | `ADD 08031234567 Ada Okafor` |
| `REMOVE <phone>` | primary occupant | `REMOVE 08031234567` |

`ADD` creates a Contact and a `Household` Unit Occupant (`can_generate_codes=1`,
`whatsapp_verified=0`, `authorised_by/on` set). The limit
(`max_code_requesters_per_unit`, default 3, **including the primary occupant**)
is enforced by `Unit.validate`; a further add replies "This household already has
3 authorised users. Remove one first." The new person is sent a best-effort
WhatsApp prompt; WhatsApp only permits free-form messages inside the 24h window,
so if it doesn't deliver, the primary occupant is told to have them send `HI`,
which starts the normal YES/NO verification. A number already registered to any
active household is refused without saying whose.

`REMOVE` revokes code rights; a `Household` member is also ended
(`active_to` = yesterday), other roles only lose code rights.

## Cancellation (immediate, one place: `Unit.on_update`)

Unused codes are cancelled when a requester is removed (desk, `REMOVE`, or
Move-out), loses `can_generate_codes`, moves out, or - for **Special** codes
only - loses the special-code right.

## Gate

`/gate` (Security Gate home page): enter the 6-digit code, see valid/invalid with
the reason (used / expired / cancelled / no such code), visitor, unit, type, time
left and uses remaining. Standard: one tap confirms the single entry. Special:
enter the **headcount** arriving now; each person is one use; refused if it
exceeds the remaining uses. Every check-in is an `Access Code Use` row (time,
gate, guard, headcount, note). `check_in` takes a row lock (`for_update`) and
re-checks status/expiry/uses inside it, so simultaneous guards can't overshoot.
Invalid-code attempts are rate limited per guard (10 per 5 minutes).

Expired codes are marked by the 5-minute scheduler job `expire_codes` and also at
verification time.

## Tests

`estate_ops/access/test_access_codes.py` (38 tests): presets, single use, expiry
at verification, special bounds/headcount, eligibility (suspended, unverified,
no right), ADD/REMOVE and the limit, cancellation on remove/move-out/revoked
right, HELP eligibility, gate permissions and what the guard can see.
