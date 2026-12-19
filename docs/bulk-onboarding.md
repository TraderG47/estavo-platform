# Bulk resident onboarding

Uses Frappe's own **Data Import** tool (Desk → Setup → Data Import → New
Data Import) — no custom importer was built; this is just the recommended
sequence and templates for it.

## Import order (dependencies matter)

1. **Block** — see `templates/block_template.csv`. Optional grouping level
   above Building (e.g. "Block A") — skip this step for estates that don't
   use blocks; Building's `Block` field isn't required.
2. **Customer** — the billable party per household/landlord. See
   `templates/customer_template.csv`. Landlords (Building owners) and each unit's
   Primary Resident go through this step — create the owner's Customer before step 3.
   Household and Staff members do **not** get a Customer of their own: they use the
   Primary Resident's.
3. **Building** — see `templates/building_template.csv`. `Block` references
   step 1 (optional); `Owner (Customer)` references a Customer from step 2.
   The **owner columns** (`Owner first name`, `Owner last name`, `Owner WhatsApp
   number`) create (or reuse, by number) the landlord's Contact and set Building's
   `Owner (Contact)`. The landlord is for administration, escalation and owner-billed
   charges only: they are not a household member and get no access-code rights.
   **Fill these (and `Owner (Customer)`) for a single-unit building, or for a building that one person owns as a
   whole.** Leave them blank only where the units of a multi-unit building have their own owners: the import refuses
   anything else.
4. **Contact** — one per person, with their WhatsApp number. **Don't
   hand-edit a CSV for this one** — in Desk, start a Data Import for
   Contact and use its own **Download Template** button. That gives you
   the exact column format for `phone_nos` (child table: `phone`,
   `is_primary_phone`, `is_primary_mobile_no`) and `links` (child table:
   `link_doctype`, `link_name` — set `link_doctype` to `Customer` and
   `link_name` to the Customer created in step 2). Set
   `is_primary_mobile_no = 1` on the WhatsApp number's row — that's the
   field the webhook actually reads (`mobile_no` itself is read-only,
   derived from this).
5. **Unit** — see `templates/unit_template.csv`. Each flat or house is a
   standalone unit. `Building` references step 3; `Owner (Customer) override` must be
   blank for a single-unit building and where the Building has an owner; where it has none, a Unit left blank has **no owner** (nothing is inherited). The billed occupant, Occupied/Vacant status and
   the owner-occupier flag are **worked out automatically** from the Primary Resident.
6. **Unit Occupant** — this is Unit's child table, not a standalone
   doctype, so it's imported *as part of* the Unit import, not separately.
   In the Unit Data Import template, the `Occupants` columns follow Frappe's
   child-table convention: `Occupants.1.Contact`, `Occupants.1.Customer`,
   `Occupants.1.Role` (see `templates/occupant_roles.md`: **Primary Resident**, **Household** or **Staff**; exactly one Primary Resident per occupied unit), `Occupants.1.Active From`,
   `Occupants.1.Can Generate Access Codes`, etc. (repeat the `.1.`, `.2.`,
   ... prefix per occupant row). Use Desk's **Download Template** for Unit
   (with "Unit Occupant" ticked as a child table to include) to get these
   columns exactly right rather than typing them from scratch. `Customer`
   on each occupant row is what the WhatsApp webhook and portal actually
   use to resolve billing — it doesn't have to match the Unit's own
   owner/occupant fields (e.g. a Household member's row still needs
   *some* Customer, usually the same one as the primary occupant).

## Gate guards

Data Import → **Gate Guard** (System Manager, Estate Administrator, Estate President, Estate Office). Columns: `Estate (Company)`,
`Full name`, `WhatsApp number`, `Session length` (`12 hours`, `24 hours`, `48 hours`, `72 hours` or `7 days`), `Default gate`.
Each row gets its own Security-Gate-only login unless `User` names an existing one. A number that belongs to a resident or
landlord is refused. Register guards before switching key login on.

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
