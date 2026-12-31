# B13 · Internet services (NETAVO)

Applies to: main, 31 Dec 2026  ·  Status: DRAFT for review (batch 4, updated for release 1b)

## What it does for the estate
_Status: **Release 1b built and tested against NETAVO's published contract; not connected to any estate yet** (NETAVO's sandbox is not available to us yet)._

If your estate's internet is provided by an ISP that uses NETAVO, ESTAVO can show each unit's internet service on the unit and let you place and release **your own holds** on it, always with a reason. ESTAVO never switches internet on, never talks to network equipment, and never builds in a username format: it asks NETAVO. An ESTAVO licence problem never cuts a resident's internet.

It is **off** until three things have happened: Flexsource assigns it to your estate, Flexsource connects it (enters the connection details), and then you switch on *ISP integration (NETAVO)* in the estate settings (B2).

## Linking a unit to a service
Open the **unit**. Under **Internet**, choose *Link to an internet service* and give the resident's internet username (or IPv4 address). ESTAVO asks NETAVO and shows you what it found (the customer's name, the plan, the address and the status); if it is the right one, confirm. A unit has one link and a service belongs to one unit. The President and Administrator link and unlink; unlinking needs a reason and is refused while a hold is on.

## The status
*Internet status* on the unit asks NETAVO and shows whether the service is on, **every reason it is off** (the ISP's billing, ESTAVO's hold, another party's hold), paid until, online or not, last seen and the plan. A daily job refreshes it too.

## Placing a hold
*Place a hold* asks for the **type** (*pause* or *suspend*; *terminate* is shown only to the Estate President), the **mode**, the **reason code**, the **reason in words** (at least 10 characters), and an attachment (required for *legal* and *security*, and for *terminate*). **A preview comes first**: NETAVO says what it would do, and you confirm. A service has at most one ESTAVO hold. If NETAVO cannot be reached the hold waits and is retried (it is never placed twice), and if NETAVO refuses it, nothing is held and the reason is recorded.

## Releasing
*Release ESTAVO's hold* needs a reason and releases only **ESTAVO's own** hold. If the service stays off for another reason (an unpaid ISP invoice), the status says so.

## When holds are paused
Flexsource can **pause** holds for your estate (a kill switch), and an ESTAVO licence on hold or an empty prepaid credit pauses them too. While paused, **no new hold can be placed; releases still go through**. If the service is switched off for your estate, every hold is released.

## What the resident sees and is told
ESTAVO tells a resident their internet is off **only after NETAVO confirms it on the network**, never before; if the network could not apply it, the estate office and Flexsource are alerted and the resident is told nothing. The resident's home page then says: *"Your internet service has been paused by the Estate Office because of <the reason in plain words>."* For unpaid dues it adds the amount and the same **Pay** button as everywhere in ESTAVO; otherwise it asks the resident to contact the estate office (the e-mail in your estate settings). The same words go by **e-mail** to the Primary Resident and the Deputy; WhatsApp follows when Meta has approved a template for it. Like every automatic message, it waits while *Automatic notifications* are off and goes at the next daily run once they are on.

The resident is told **"your internet is back" only when the service is really on again**, not when you release your hold: if the internet provider's own bill is unpaid the service stays off, and the page says *"Your internet provider also needs payment. Please pay your provider directly."* (ESTAVO never shows the provider's account numbers.)

## Ending a service (terminate)
Only the **Estate President** can ask to end a service, with the decision attached. It is **not sent** to the provider: it waits as an **Approval Request** for another President, or, if yours is the only one, for an Estate Administrator who must give a reason. Nobody approves their own request. A rejection closes it; nothing was sent.

## What the provider can tell ESTAVO
NETAVO sends ESTAVO notices through Flexsource's receiver (never straight to your estate): that a hold was applied or failed on the network, that a service came back, was cancelled or changed customer, and that the provider changed your estate's connection (for example took a block out of your scope, or deactivated the connection). ESTAVO keeps every one of them (*ISP Event*, never deleted). A unit the provider took out of scope is marked so and no hold touches it; a service the provider's own staff took over is marked *no longer ESTAVO's* and ESTAVO never releases it. A changed customer on a service is flagged on the unit for you to check.

## The record
Every hold, release and call to NETAVO is recorded: who asked, why, the reference, the answer. Nothing is ever deleted. **Not in this release:** automatic holds by rule (for example unpaid dues) and collecting internet bills; they come later.
