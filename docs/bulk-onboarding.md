# Bulk resident onboarding

Uses Frappe's own **Data Import** tool (Desk → Setup → Data Import → New
Data Import) — no custom importer was built; this is just the recommended
sequence and templates for it.

## Import order (dependencies matter)

1. **Block** — see `templates/block_template.csv`.
2. **Customer** — the billable party per household/landlord. See
   `templates/customer_template.csv`.
3. **Contact** — one per person, with their WhatsApp number. **Don't
   hand-edit a CSV for this one** — in Desk, start a Data Import for
   Contact and use its own **Download Template** button. That gives you
   the exact column format for `phone_nos` (child table: `phone`,
   `is_primary_phone`, `is_primary_mobile_no`) and `links` (child table:
   `link_doctype`, `link_name` — set `link_doctype` to `Customer` and
   `link_name` to the Customer created in step 2). Set
   `is_primary_mobile_no = 1` on the WhatsApp number's row — that's the
   field the webhook actually reads (`mobile_no` itself is read-only,
   derived from this).
4. **Unit** — see `templates/unit_template.csv`. `Owner (Customer)` /
   `Billed Occupant (Customer)` reference the Customer names from step 2.
5. **Unit Occupant** — this is Unit's child table, not a standalone
   doctype, so it's imported *as part of* the Unit import, not separately.
   In the Unit Data Import template, the `Occupants` columns follow Frappe's
   child-table convention: `Occupants.1.Contact`, `Occupants.1.Role`,
   `Occupants.1.Active From`, `Occupants.1.Can Generate Access Codes`, etc.
   (repeat the `.1.`, `.2.`, ... prefix per occupant row). Use Desk's
   **Download Template** for Unit (with "Unit Occupant" ticked as a child
   table to include) to get these columns exactly right rather than typing
   them from scratch.

## Single resident

For one resident at a time instead of a bulk file, use the **Onboard
Resident** button on the Unit form (Estate Office role or above) — creates
the Customer (or reuses an existing one you pick), Contact, and the Unit
Occupant row in one step.

## After importing

- Numbers aren't live on WhatsApp until `whatsapp_verified` is set on their
  Unit Occupant row (an admin can tick it directly, or the resident
  verifies themselves once that flow exists — see estate_ops's README,
  "Access codes (deferred)"). Verification is also what triggers their
  Website User getting created for portal access.
