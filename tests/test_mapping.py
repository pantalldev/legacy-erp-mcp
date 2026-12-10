from datetime import date
from decimal import Decimal

import pytest

from erp import seed
from legacy_erp_mcp import mapping as m


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("20261103", date(2026, 11, 3)),
        ("11/03/26", date(2026, 11, 3)),
        ("03-NOV-2026", date(2026, 11, 3)),
        (" 03-nov-2026 ", date(2026, 11, 3)),
    ],
)
def test_three_date_formats(raw, expected):
    assert m.parse_date(raw) == expected


@pytest.mark.parametrize("raw", ["2026-11-03", "3/11/2026", "", "20261340", "31-FOO-2026"])
def test_unknown_or_invalid_dates_are_refused(raw):
    with pytest.raises(m.MappingError):
        m.parse_date(raw)


def test_every_seeded_date_parses():
    from erp.core import ErpCore

    c = ErpCore()
    for (d,) in c.conn.execute("SELECT ORDER_DT FROM SOHEAD UNION ALL SELECT INV_DT FROM INVOICE"):
        m.parse_date(d)


@pytest.mark.parametrize(
    "raw,val", [("1,234.5", "1234.50"), ("12", "12.00"), ("0.42", "0.42"), ("$9.75", "9.75")]
)
def test_money(raw, val):
    assert m.parse_money(raw) == Decimal(val)


@pytest.mark.parametrize("raw", ["", "12.3.4", "abc", "1 234"])
def test_bad_money(raw):
    with pytest.raises(m.MappingError):
        m.parse_money(raw)


@pytest.mark.parametrize(
    "code,f",
    [("EA", 1), ("DZ", 12), ("CS12", 12), ("BX50", 50), ("PK3", 3), ("GAL", 1), ("cs24", 24), ("BX", 1)],
)
def test_uom_factor(code, f):
    assert m.uom_factor(code) == f


@pytest.mark.parametrize("code", ["CS", "PALLET", "", "CS1234"])
def test_unknown_uom_refused(code):
    with pytest.raises(m.MappingError):
        m.uom_factor(code)


def test_base_units():
    assert m.to_base_units(14, "CS12") == 168
    assert (
        m.base_unit_name("PK3") == "EA" and m.base_unit_name("BX") == "BX" and m.base_unit_name("DZ") == "EA"
    )


@pytest.mark.parametrize(
    "raw,kg",
    [("1.1 LB", "0.499"), ("45 G", "0.045"), ("0.04 KG", "0.040"), ("4.8 OZ", "0.136"), ("18LB", "8.165")],
)
def test_weights(raw, kg):
    assert m.parse_weight_kg(raw) == Decimal(kg)


@pytest.mark.parametrize(
    "raw", ["so 100023", "100023", "SO#100023", "SO-100023", "so100023", "ORDER: 100023"]
)
def test_order_numbers(raw):
    assert m.normalize_order_no(raw) == "SO-100023"


@pytest.mark.parametrize("raw", ["SO-1000", "INV-70001", "abc", "SO-1000234"])
def test_bad_order_numbers(raw):
    with pytest.raises(m.MappingError):
        m.normalize_order_no(raw)


def test_extract_order_refs_from_notes():
    text = "Ref prior order SO-100023, cust called re: 100045 and so#100051; again SO-100023. PO1234"
    assert m.extract_order_refs(text) == ["SO-100023", "SO-100045", "SO-100051"]


def test_phone_and_postcode():
    assert m.normalize_phone("(555) 010-2231") == m.normalize_phone("555.010.2231") == "5550102231"
    assert m.normalize_phone("+1 555 010 2231") == "5550102231"
    assert m.normalize_postcode("48201-1104") == "48201"


def test_status_codes_all_map():
    for key, codes in seed.ORDER_STATUS_CODES.items():
        for c in codes:
            assert m.order_status(c)["status"] == key
    for key, codes in seed.INVOICE_STATUS_CODES.items():
        for c in codes:
            assert m.invoice_status(c) == key
    assert m.order_status("ZZ")["status"] == "unknown"
    with pytest.raises(m.MappingError):
        m.invoice_status("ZZ")


def _records():
    return [
        m.CustomerRecord(
            c[0],
            m.clean_text(seed.pad(c[1])),
            m.normalize_phone(c[2]),
            m.normalize_postcode(c[3]),
            date.fromisoformat(c[4]),
        )
        for c in seed.CUSTOMERS
    ]


def test_clustering_matches_ground_truth():
    ents = m.cluster_customers(_records())
    got = sorted(sorted(e.erp_ids) for e in ents)
    truth = {}
    for c in seed.CUSTOMERS:
        truth.setdefault(c[5], []).append(c[0])
    assert got == sorted(sorted(v) for v in truth.values())


def test_similar_names_alone_do_not_merge():
    ents = {e.customer_id: e for e in m.cluster_customers(_records())}
    assert ents["C00017"].erp_ids == ["C00017"] and ents["C00018"].erp_ids == ["C00018"]
    assert ents["C00055"].erp_ids == ["C00055"]


def test_display_name_prefers_accented_mixed_case():
    ents = {e.customer_id: e for e in m.cluster_customers(_records())}
    assert ents["C00031"].name == "Café Lumière Wholesale"
    assert ents["C00031"].customer_id == "C00031"  # oldest record is primary


ENT = {c[0]: c[5] for c in seed.CUSTOMERS}


@pytest.mark.parametrize(
    "query,expected",
    [
        ("brightwater supply", "brightwater"),
        ("Bright Water Supply Co", "brightwater"),
        ("BRIGHTWTR", "brightwater"),
        ("cafe lumiere", "lumiere"),
        ("halvorsen and sons", "halvorsen"),
        ("Mueller Industrietechnik", "muller"),
        ("westbrook garden centre and nursery", "westbrook"),
        ("Okonkwo", "okonkwo"),
        ("Kestrel Fasteners", "kestrel_fasteners"),
        ("kestrel fastener supply", "kestrel_supply"),
        ("pinecrest riverside", "pinecrest_river"),
        ("94", "ashford"),
    ],
)
def test_fuzzy_search_confident(query, expected):
    r = m.rank_customers(query, m.cluster_customers(_records()))
    assert r["verdict"] == "confident"
    assert ENT[r["matches"][0][1].customer_id] == expected


@pytest.mark.parametrize(
    "query,verdict",
    [
        ("kestrel", "ambiguous"),
        ("pinecrest hardware", "ambiguous"),
        ("Acme Hardware", "weak"),
        ("Quillfeather Traders", "no_match"),
    ],
)
def test_fuzzy_search_refuses_to_guess(query, verdict):
    assert m.rank_customers(query, m.cluster_customers(_records()))["verdict"] == verdict
