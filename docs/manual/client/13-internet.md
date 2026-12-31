# B13 · Internet services (NETAVO)

Applies to: main, 31 Dec 2026  ·  Status: DRAFT for review (batch 4)

## What it does for the estate
_Status: **Built and tested against NETAVO's published contract; not connected to any estate yet** (NETAVO's sandbox is not available to us yet)._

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

## The record
Every hold, release and call to NETAVO is recorded: who asked, why, the reference, the answer. Nothing is ever deleted. **Not in this release:** automatic holds by rule (for example unpaid dues), resident notices about a hold, and collecting internet bills; they come later.
