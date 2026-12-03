# Failed password, login, pay and issue links

Recorded in **Activity Log** (operation *Login*, status *Failed*), with the visitor's address (set by the trusted
proxy), the user agent and whether the link was *Opened* or *Submitted*. The user is filled in only when it can be
worked out from our own records. No token, key or part of a link is stored. System Managers can read the log;
Frappe clears it after its usual retention.

| Link | Subjects |
|---|---|
| Set / reset password (welcome email, Forgot Password, Reset Password) | Expired password reset link used; Already-used password reset link; Invalid password reset link |
| WhatsApp RESET | Expired WhatsApp RESET link; Already-used WhatsApp RESET link (otherwise Invalid password reset link) |
| WhatsApp LOGIN | Expired WhatsApp LOGIN link; Already-used WhatsApp LOGIN link |
| Email login link, or any unknown login key | Expired login link; Already-used login link; Invalid or expired login link |
| Pay link `/p/…` | Expired pay link; Tampered pay link (bad signature); Invalid pay link (genuine, but the account is gone or moved out) |
| Issue link `/i/…` | Expired issue link; Tampered issue link; Invalid issue link |

The visitor sees exactly what they saw before. Code: `portal/link_log.py`; core's `update_password` and
`login_via_key` are wrapped through `override_whitelisted_methods`, no core file is edited.

**Telling used from expired.** Core forgets a spent key, so *Link Trace* keeps a keyed one-way hash of WhatsApp
links and of used keys for 30 days (purged daily). Limits: a link used before this was released, one replaced by a
newer link (except WhatsApp RESET, which names the user), or one older than 30 days shows as *Invalid*. An email
login link that expired unused cannot be told from an unknown one.

**Opened.** Mail scanners that open links will appear as *Opened* entries. The pay page's 5-second status poll is
not recorded.

**Flood protection.** At most 20 rows per address per hour; further attempts are counted and noted on the last row.

**Alert.** More than *Estate Settings > Failed link attempts that raise an alert* (default 10) in an hour from one
address or for one user: one email to the System Managers per address or user per hour, at most 5 an hour.
