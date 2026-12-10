# Mapping rules

How raw fields from the fictional ERP become clean values. Code: `src/legacy_erp_mcp/mapping.py`.
Tests: `tests/test_mapping.py`. The general rule: **refuse what does not match a known pattern**
rather than guess. A refused value surfaces as `ERP_DATA_UNREADABLE` or `INVALID_ARGUMENT`.

## Dates
Three formats, from three eras of the legacy screens:

| Raw | Pattern | Example |
|---|---|---|
| `YYYYMMDD` | `^\d{8}$` | `20261103` |
| `MM/DD/YY` (US order) | `^\d{2}/\d{2}/\d{2}$` | `11/03/26` |
| `DD-MON-YYYY` | `^\d{2}-[A-Za-z]{3}-\d{4}$` | `03-NOV-2026` |

Two-digit years use Python's pivot (`00-68` -> 20xx, `69-99` -> 19xx). ISO dates (`2026-11-03`) and
day-first slashes are refused: they never occur in this ERP, so seeing one means something is wrong.
Output is ISO 8601.

## Money
Strip `$` and thousands separators, require `-?\d+(\.\d+)?`, quantise to 2 places as `Decimal`.
`1,234.5` -> `1234.50`. Never floats. Currency is always USD in this ERP.

## Units of measure
Every quantity is converted to **base units** (the smallest sellable unit) before any comparison.

| Code | Base units |
|---|---|
| `EA`, `GAL`, `BX`, `PK` | 1 |
| `DZ` | 12 |
| `CS<n>`, `BX<n>`, `PK<n>` | n (for example `CS12` = 12, `BX50` = 50, `PK3` = 3) |
| bare `CS`, anything else | refused |

The base unit is named after the sell unit when that holds one (`BX`, `GAL`, `EA`), otherwise `EA`.
Asking for `EA` of an item counted in boxes is refused rather than silently answered in boxes.
Inventory is stored in the *stock* unit (`14 CS12`) and answered in the unit asked for (`168 BX`,
`14 CS12`). On orders, a quantity in another unit is converted to the sell unit only when exact
(24 EA of an item sold by the dozen -> 2 DZ; 25 EA is refused).

Weights: `LB`, `KG`, `G`, `OZ` -> kilograms, 3 places.

## Identifiers
- Orders: `SO-100023`, `100023`, `so 100023`, `SO#100023`, `ORDER: 100023` -> `SO-100023` (six digits).
- Items: `hw1001`, `HW 1001`, `hw-1001` -> `HW-1001`.
- Invoices: `70001`, `INV-70001` -> `INV-70001` (the raw ERP number is kept alongside).
- Order numbers in free text are extracted (`extract_order_refs`) only for display as
  `mentioned_orders`. They are never acted on.
- Phones: digits only, a leading US `1` dropped. Postcodes: first five characters.
- Names: CHAR(30) padding stripped and whitespace collapsed. A name 30 characters long is assumed
  truncated (`name_truncated_in_erp: true`).

## Status codes

| Meaning | Codes |
|---|---|
| open | `O`, `OP`, `OPEN`, `10` |
| on_hold | `H`, `HLD`, `20` |
| backordered | `B`, `BO`, `25` |
| shipped | `S`, `SHP`, `30` |
| closed | `C`, `CLS`, `40` |
| cancelled | `X`, `CAN`, `99` |
| invoice unpaid / partial / paid | `U`, `UNPD` / `PP`, `PART` / `P`, `PD` |

Unknown order codes map to `unknown` (shown, not guessed). When writing, the server uses the
one-letter codes (`O`, `H`, `X`), the convention the legacy screens use.

## Duplicate customers
Two records are the same customer when **the 10-digit phone matches**, or when **the names are
near-identical (similarity >= 0.88) and the 5-digit postcode matches**. Similar names alone never
merge: the data has two different "Kestrel" companies and two "Pinecrest Hardware" branches.
Clusters use union-find; the oldest record is the primary, and its id is the `customer_id`.
New orders are always written against the primary record. The display name prefers a record keyed
in mixed case (it keeps accents and `&`).

## Fuzzy search
Names are folded (accents removed, `&` -> `and`, punctuation dropped, `co inc ltd llc corp the and of`
dropped). Score = max of:
- a whole-string ratio on the joined tokens (handles `bright water` vs `brightwater`, `brightwtr`);
- 0.9 when the query is a prefix of the name (`okonkwo`), 0.95 when a 30-character (truncated)
  name is a prefix of the query;
- a token score `0.7 * query coverage + 0.3 * name coverage`, so `kestrel` scores both Kestrels alike.

An exact ERP id scores 1.0. Verdict: `confident` when the best is >= 0.8 and at least 0.08 ahead of
the runner-up; `ambiguous` when the gap is < 0.08; `weak` when below 0.8; `no_match` when nothing
reaches 0.6. Tools tell the model to act only on `confident`.
