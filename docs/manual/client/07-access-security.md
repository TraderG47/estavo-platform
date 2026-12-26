# B7 · Access and security

Applies to: main @ fb6ad5c, 26 Dec 2026  ·  Status: DRAFT for review (batch 3)

## Gate access, QR codes, visitors, check-in notices
_Status: **Live**_ (QR codes, guard key login: off unless switched on in B2)

- **Access codes** are 6-digit codes a resident gets for a visitor, from WhatsApp or from the portal (**My estate → Access codes**). A **Standard** code is for one entry and lasts the time chosen (15 minutes to a day; default 1 hour). A **Special** code is reusable (a limited number of uses and days) and only for occupants the Estate Administrator has granted special-code rights; the Estate Administrator and Estate Office can also issue codes directly. A resident can request codes only when verified, living in an active unit, and not suspended for non-payment.
- **At the gate:** the guard opens the **gate page** (`/gate`), enters the code and sees valid or invalid with the reason (used, expired, cancelled, no such code), the visitor, the unit, and the time or uses left. A Standard code is confirmed with one tap; for a Special code the guard enters the **headcount** arriving now. Each check-in is recorded (time, gate, guard, headcount). Invalid attempts are rate-limited.
- **Gates:** your estate has gates (for example Main Gate and Back Gate); a guard's gate is preselected on the page.
- **Check-in notice:** when a visitor is checked in, the resident who issued the code is told on WhatsApp (when WhatsApp is on and the setting *Notify the code issuer on check-in* is on).
- **QR codes:** if switched on for your estate (B2), a code can be sent as a picture with a QR the visitor shows at the gate for the guard to scan.
- **Guard sign-in:** guards sign in on the gate page; where *Guard login with one-time keys* is on, with a key sent by WhatsApp. A guard who does not sign in for the number of days set is disabled automatically.
- **Cleared exits:** at move-out the guard can search **Cleared exits** to confirm a departure.
- **History:** **Access Code History** shows what happened to a visitor's code (used, expired, cancelled, by whom); **Gate Duty** and **Access Holds** are the related reports. A suspended unit's codes are cancelled and new ones refused until the account is restored.
- **Outages:** if the gate page cannot be reached (an outage, no network or power), guards record visits by hand. A pause of the staff tools (B9) does **not** stop the gate: it keeps verifying the codes already issued and logging entries.
