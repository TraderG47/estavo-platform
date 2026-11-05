# Placeholder resident emails

Residents without a real address get a placeholder User/Contact email
(`<customer>@residents.invalid`, or the estate's configured
`resident_email_domain`; the User is flagged `is_placeholder_email`). **Nothing
may ever be emailed to these.**

Implemented in `estate_ops/email_filter.py`, active in every process (web,
workers, scheduler, console) because `estate_ops/__init__.py` installs it on
import:

1. **Before the queue:** `QueueBuilder.final_recipients/final_cc/final_bcc`
   (the choke point behind `frappe.sendmail`) drop placeholder addresses. If
   nothing is left, no Email Queue row is created at all.
2. **Safety net:** an `Email Queue` `before_insert` doc event strips placeholder
   recipient rows for code that calls `EmailQueue.new` directly.
3. **Autocomplete:** `override_whitelisted_methods` replaces
   `frappe.email.get_contact_list` (the email dialog's To/Cc/Bcc suggestions)
   so placeholders are never offered; a Contact's real addresses still are.

An address counts as placeholder if it ends in `@residents.invalid`
(case-insensitive, display names ignored) **or** belongs to a User with
`is_placeholder_email = 1`.

Every dropped address is logged to `logs/estate_ops_email.log` (in the bench
`logs/` directory, i.e. `sites/../logs` inside the containers).

Tests: `estate_ops/utils/test_placeholder_email.py` (placeholder-only mail is
never queued, mixed To/Cc/Bcc is stripped, direct `EmailQueue.new` is stripped,
autocomplete excludes placeholders).

Caveat: the QueueBuilder layer wraps a Frappe internal. If a Frappe upgrade
renames those methods, `install()` silently does nothing for them and the
tests fail -- that is the signal to re-point it.
