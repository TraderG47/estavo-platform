# Occupant roles (Unit Occupant)

Each Unit has **exactly one Primary Resident** when occupied, plus any number of
**Household** and **Staff** members. There is no "Owner" or "Tenant" role: who owns
the building is recorded on the **Building** (Owner Customer / Owner Contact), and
whether the Primary Resident is also the owner is worked out automatically
(Unit.owner_occupied).

| Occupant row column | Value |
|---|---|
| `Occupants.1.Role` | `Primary Resident`, `Household` or `Staff` |
| `Occupants.1.Customer` | the Primary Resident's own Customer; Household and Staff use the **same** Customer as the Primary Resident |
