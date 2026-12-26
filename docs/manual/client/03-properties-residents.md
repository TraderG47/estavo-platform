# B3 · Properties and residents

Applies to: main @ 1249f42, 26 Dec 2026  ·  Status: DRAFT for review (batch 3)

## Buildings, units, owners, occupants
_Status: **Live**_

- **Structure:** Blocks contain Buildings, Buildings contain **Units**. A unit has a type (Standalone, Terrace, Flat and so on) which decides its default charges (B4). Only the Estate Administrator and Estate President change the structure; the Estate Office and Finance Office can read it.
- **Owner and occupants:** each unit has an **owner** (the landlord, who may or may not live there) and **occupants** (Unit Occupants): a **Primary Resident** who runs the household, an optional **Deputy**, **Household** members and **Staff** (domestic staff, for example). Open a unit to see all its occupants.
- Find a unit by its address ("House 5", "House 17, Unit 2", "House 18, Flat 2").
- Many residents are loaded in bulk at the start with the CSV templates and Frappe's Data Import (your onboarding contact gives you these); after that, people are added one at a time as below.

## The resident lifecycle (adapted from the staff guide, Kingsbay-specific items removed)
_Status: **Live**_

1. **Onboard a resident** (Estate Office or Administrator): open the unit and click **Onboard Resident**. Add the **Primary Resident** first; Household and Staff then join their account.
2. **Verification:** each person with a phone number is asked on WhatsApp "Are you …?" (when automatic messages are switched on for your estate). Someone who says they never got it: open their row on the unit and click **Send fresh verification**. A number that replied NO, or never answered, needs the number corrected first.
3. **Deputy:** on the unit, **Deputy** → **Appoint Deputy** or **Remove Deputy** (the person must be verified).
4. **Change the Primary Resident** (Administrator; a reason is required) and **special-code rights** on an occupant row (Administrator).
5. **Move-out** (Administrator; Estate Office cannot): archive or move out a unit's occupants. With *Two-step move-out* on, a move-out is **initiated** and later **completed**. Depending on your estate's settings (B2): the landlord may have to **clear** the move-out; an exit form is produced for every move-out (and e-mailed to staff); any debt may move to the landlord; credit left over can become a refund due within the set number of working days; a unit's access can be put on **hold** while the move-out is open.
6. **Arrival:** if *Arrival grace* is on, the month a resident arrives is not billed.
7. **Former residents:** records of people who have left are kept for the period your estate has set (*Keep Former Resident records for (years)*), never deleted early. Report: **Former Residents**.

**You cannot** act on your own household's account: the system refuses, and another manager must do it. What staff do on related accounts is listed in **Staff actions on related accounts** (Administrator and Finance Office).
