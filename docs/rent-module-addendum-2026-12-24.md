# Rent module addendum (24 Dec 2026)

Append this to `docs/spec-rentals-module.md` as section 17, and add a note at the top of the file saying the module is now called the **Rent module** and that section 17 wins where it differs from earlier sections. The fee side stays as the licence wallet spec defines it (section 9 there): no ESTAVO fee or VAT line on any renter's invoice.

## 17. Additions, 24 Dec 2026 (Gabriel)

### 17.1 Name and scope
- The module is the **Rent module** (feature key stays `rentals`). It's enabled for clients deployed for the rental use case (`tenant_type = rental`), and optionally for estate clients.

### 17.2 Rent frequencies
- Rent can be billed **monthly, quarterly, half-yearly or yearly**, always in advance. Each client chooses which frequencies it offers (default: quarterly, half-yearly, yearly).
- The 12-month advance limit stays: one invoice never covers more than 12 months.
- Invoice lead days default by frequency: monthly 7, quarterly 14, half-yearly 21, yearly 30.
- **A receipt is issued automatically for every payment,** online or recorded offline. It's a PDF on the client's letterhead, sent by email and WhatsApp, and kept in the renter's portal.

### 17.3 Tenant registration page (self-service, with NIN verification)
- **An invitation, not an open form.** Staff invite a prospective renter for a specific unit. The renter gets a one-time link by WhatsApp or email, valid for 7 days, to a registration page. No public sign-up.
- **What the renter provides:**
  - full name as on their ID, date of birth, phone (confirmed by an OTP), email;
  - **NIN** (11 digits);
  - current or last address, and how long they lived there;
  - the **landlord or agent at the last address:** name and phone;
  - occupation and employer or business, with a work address;
  - emergency contact or next of kin: name, relationship, phone;
  - guarantor (optional, if the client requires one): name, phone, address, occupation;
  - number of adults and children who will live in the unit;
  - **photo ID upload:** one of a driver's licence, international passport, voter's card or NIN slip, front and back where relevant, plus an optional selfie;
  - consent checkboxes (17.4).
- **NIN verification** goes through a **licensed verification provider** (for example Youverify, Prembly/IdentityPass, Dojah or Korapay), chosen in config and swappable, never hard-coded:
  - Every check needs the renter's **explicit consent**, which is recorded. Providers require a consent flag on each check, and NIMC's NINAuth system is consent-based.
  - The check matches the NIN against the **name and date of birth** entered. The result is Match, Partial match or No match, and it's shown to staff.
  - Stored: the result, the provider's reference, the date and the matched name. **The NIN itself is masked**, with only the last 4 digits shown. **The photo the provider returns is never stored.**
  - The cost of each check is metered to the client's prepaid credit, like WhatsApp, at the provider's rate plus a margin.
  - If the provider is down, the registration is saved as "NIN check pending" and retried. It's never auto-approved.
- **Review flow:** the record moves from `Submitted` to `Under review` (staff check the ID upload and the NIN result, and optionally call the previous landlord), then to `Approved` or `Rejected`, with a reason. Approval can require the primary owner's agreement (a client setting). Approval creates the renter, ready for a lease (section 4).
- Staff can also enter a registration on the renter's behalf, but the renter still gives consent through their own OTP-confirmed link.

### 17.4 Data protection (Nigeria Data Protection Act 2023)
- **A privacy notice on the registration page:** who the data controller is (the client), with Flexsource as processor; the purpose (tenancy vetting and management); what's collected; how long it's kept; who it's shared with (the verification provider only); and the renter's rights.
- **Separate consents,** each recorded with its time, IP address and version: (a) processing for tenancy; (b) NIN verification by the named provider; (c) contacting the previous landlord and the guarantor.
- **Minimum data:** collect only the fields above, and nothing optional unless the client turns it on.
- **ID images and documents:**
  - stored as private files, visible only to the client's staff roles with a need and to the renter;
  - never sent by WhatsApp;
  - every view is logged.
- **Retention:**
  - rejected applications are deleted 90 days after the decision;
  - approved renters' ID images are deleted 12 months after the lease ends, unless a dispute is open;
  - verification results are kept with the lease records.
- **Flexsource's role:** it's the processor, and needs a processing agreement in each client's contract. Flexsource does a short data protection impact assessment for the platform itself before the first live client.

### 17.5 Reminders to landlords and renters
- Every reminder in section 11 goes to **both the renter and the building's owners** (primary owner always; co-owners if they opt in). Each message is worded for its audience.
- **Channels:** email, plus WhatsApp as a pointer to the message board (17.6), within the opt-in rules.
- **Owners also get:** rent due soon, rent paid, rent overdue, lease expiring, and quit notice served.

### 17.6 Notices through the message board (open and acceptance tracking)
- Quit notices, rent review notices, renewal offers, move-out settlements and exit certificates are delivered through the **message board**: the secure portal notice with a personal link, WhatsApp and email pointers, and a read tracker, as built for Kingsbay announcements.
  - **Kingsbay's announcements feature is in the old repo.** It needs porting into estavo-platform as a shared component (announcements plus notices); it isn't rebuilt from scratch.
- **Each notice records:**
  - when it was sent, and by which channels;
  - **when it was first opened** (through the personal link, after the renter signs in or confirms by OTP);
  - **when it was acknowledged** (the "I have received this notice" button);
  - for rent reviews and renewal offers, **Accept / Object / Decline**, with the time.
- **If a notice isn't opened within N days** (default 3), staff are alerted and the pointer is sent again. Staff can also record service by hand delivery or post, with a scan of the signed copy.
- **Scheduling:** the landlord or operator writes the notice, picks a send date, and the system sends it on that date. Notice periods (section 14) are checked against the scheduled date.
- **Legal note:** a portal opening or acknowledgement is strong evidence of receipt, but it only counts as legal service if the **tenancy agreement includes a clause agreeing to electronic service of notices.** Add that clause to the client's agreement template, and keep hand-delivery service as the fallback. The clause and its wording are the client's responsibility (17.8 item 3).

### 17.7 Changes to earlier sections
- **Section 4:** frequency is now as in 17.2. Lease activation needs an **Approved registration** (17.3) for each renter, in addition to the signed agreement.
- **Sections 9 and 10:** notices are delivered through the message board (17.6).
- **Section 11:** reminders go to owners too (17.5).
- **Section 13:** templates are added for the registration invitation, the registration outcome, the receipt, and the message-board pointers for each notice type.
- **New tests:**
  - an invitation link works once and expires;
  - the OTP confirms the phone;
  - NIN check results: match, partial, no match, and provider down;
  - consent is required before a check;
  - the NIN is masked in every view;
  - the provider's photo is never stored;
  - ID images are visible only to the right roles, and every view is logged;
  - retention deletes on schedule;
  - quarterly and half-yearly schedules;
  - a receipt for each payment;
  - an owner copy of each reminder;
  - notice open, acknowledgement and acceptance timestamps;
  - the unopened alert after N days;
  - a scheduled send on the right date;
  - the notice period checked against the scheduled date.

### 17.8 Decisions (Gabriel, 24 Dec 2026)
1. **Guarantor:** required by default. A client can switch it off.
2. **Owner approval of applicants:** on by default. After staff review, the primary owner approves or rejects in the owner portal or on WhatsApp, and the lease can't proceed without that approval. A client can switch it off.
3. **Legal documents are handled offline.** The client and its lawyer vet the tenancy agreement, the notice wording (Notice to Quit, Rent Review Notice and the rest), the electronic-service clause and the privacy notice outside ESTAVO. **ESTAVO assumes every document and template a client uploads or sends has already been vetted or issued by the client's lawyer.** ESTAVO doesn't review legal content and doesn't block on legal checks. It enforces only the configured notice periods and keeps the delivery and acknowledgement records. The client terms of service say the client is responsible for the legal content of its documents. The earlier "confirm with a lawyer before go-live" notes in sections 14 and 17.6 are replaced by this rule: they are now client responsibilities, not ESTAVO steps.
4. **Verification provider:** still open (Q). Build against a provider interface with a test-mode provider. Price comparison, Dec 2026:
   - **Monnify:** ₦60 per NIN check, published price;
   - **Ninja:** ₦100 per NIN lookup, published price;
   - **Dojah:** from about $0.04–0.06 per call (roughly ₦60–90), with the exact NIN rate shown after sign-up;
   - **Prembly:** from $0.50 per check;
   - **Youverify and Korapay:** no published prices; contact sales.

   Suggested: Monnify first, Dojah as the alternative.
