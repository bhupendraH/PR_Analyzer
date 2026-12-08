"""Evidence checks on a built Table: the data must back the reviewer's column mapping.

A check that needs an unmapped field is omitted, except required_fields which fails.
NOTE: the spec's OCR check "page amounts sum to the printed page total" is NOT
implemented, because the recipe schema has no way to mark a total row.
"""
import re
from collections import OrderedDict
from dataclasses import dataclass

from pr_intake import limits
from pr_intake.gstin import is_valid_gstin
from pr_intake.recipe import Table
from pr_intake.values import parse_amount, parse_date

_CUSTOMER = re.compile(r"customer|buyer|client|billto|shipto")
_TAX = ("cgst", "sgst", "igst")
_MONEY = ("spend_value", "taxable", *_TAX, "invoice_total")  # not quantity / unit_rate


@dataclass
class Check:
    name: str
    passed: bool
    code: str
    where: str = ""  # OCR checks: first failing location ("p<page>:L<n>", "page:<n>" or a row location)


def _amt(v):
    try:
        return parse_amount(v)
    except ValueError:
        return None


def _num(v) -> float:
    return _amt(v) or 0.0


def _gstin_ok(v: str) -> bool:
    return is_valid_gstin(v.upper().replace(" ", ""))


def _gstin_values(t: Table):
    for i, r in enumerate(t.rows):
        v = r.get("supplier_gstin", "").strip()
        if v and v.upper() != "UNREGISTERED":
            yield i, v


def _supplier_evidence(r: dict) -> list[str]:
    """What identifies a line's supplier: a valid GSTIN and/or a name, normalised. Placeholders don't count."""
    out = []
    g = re.sub(r"\s", "", r.get("supplier_gstin", "")).upper()
    if g and _gstin_ok(g):
        out.append("G:" + g)
    n = re.sub(r"\s", "", r.get("supplier_name", "")).upper()
    if n:
        out.append("N:" + n)
    return out


def _split_by_supplier(rows: list[dict], idxs: list[int]) -> list[list[int]]:
    """Split one doc ref's lines into suppliers. Lines sharing a valid GSTIN or a name are one supplier;
    a line with neither belongs to the line before it. Two suppliers may use the same doc ref."""
    parent = list(range(len(idxs)))

    def find(a):
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    seen: dict[str, int] = {}
    for k, i in enumerate(idxs):
        ev = _supplier_evidence(rows[i])
        if not ev and k:
            parent[find(k)] = find(k - 1)
        for e in ev:
            if e in seen:
                parent[find(k)] = find(seen[e])
            else:
                seen[e] = k
    parts: OrderedDict[int, list[int]] = OrderedDict()
    for k, i in enumerate(idxs):
        parts.setdefault(find(k), []).append(i)
    return list(parts.values())


def _documents(t: Table) -> "OrderedDict[tuple[str, int], list[int]]":
    """Rows per document, keyed by (doc ref, supplier part within that doc ref)."""
    by_ref: OrderedDict[str, list[int]] = OrderedDict()
    for i, r in enumerate(t.rows):
        ref = r.get("doc_ref", "").strip()
        if ref:
            by_ref.setdefault(ref, []).append(i)
    parts = [((ref, n), part) for ref, idxs in by_ref.items()
             for n, part in enumerate(_split_by_supplier(t.rows, idxs))]
    return OrderedDict(sorted(parts, key=lambda kv: kv[1][0]))  # in row order of each document's first line


def _arith_docs(t: Table) -> list[tuple[list[int], bool]]:
    """Eligible documents: (row indexes, within tolerance)."""
    out = []
    for idxs in _documents(t).values():
        first = t.rows[idxs[0]]
        if not first.get("invoice_total", "").strip() or _amt(first["invoice_total"]) is None:
            continue
        if "transaction_type" in t.fields and first.get("transaction_type", "").strip().lower() == "journal":
            continue
        taxable = sum(_num(t.rows[i].get("taxable")) for i in idxs)
        tax = sum(_num(t.rows[i].get(f)) for i in idxs for f in _TAX)
        if taxable == 0 and tax == 0:  # no tax breakdown recorded: cannot be checked arithmetically
            continue
        s = taxable + tax
        out.append((idxs, abs(s - _num(first["invoice_total"])) <= limits.ARITH_TOL))
    return out


def _arith_possible(m: set) -> bool:
    return {"taxable", "invoice_total"} <= m and bool(m & set(_TAX))


def quality_notes(t: Table) -> list[str]:
    """Data-quality findings as run-note text. They never reject a file.

    Each note gives a count and the first failing row location, never cell text.
    """
    m = set(t.mapping)
    notes: list[str] = []

    def note(bad: list[int], total: int, what: str) -> None:
        if bad:
            notes.append(f"{len(bad)} of {total} {what} (first at {t.locations[bad[0]]})")

    if "doc_ref" in m:
        note([i for i, r in enumerate(t.rows) if not r.get("doc_ref", "").strip()], len(t.rows),
             "rows have no document reference")
    if "supplier_gstin" in m:
        gv = list(_gstin_values(t))
        note([i for i, v in gv if not _gstin_ok(v)], len(gv), "supplier GSTINs are not valid")
    if "invoice_date" in m:
        dv = [(i, r["invoice_date"].strip()) for i, r in enumerate(t.rows) if r.get("invoice_date", "").strip()]
        note([i for i, v in dv if parse_date(v) is None], len(dv), "invoice dates could not be read")
    av = [(i, r[f]) for i, r in enumerate(t.rows) for f in _MONEY if f in m and r.get(f, "").strip()]
    note([i for i, v in av if _amt(v) is None], len(av), "amounts are not numbers")
    if _arith_possible(m):
        docs = _arith_docs(t)
        note([idxs[0] for idxs, ok in docs if not ok], len(docs),
             f"invoices: taxable + tax differs from invoice total by more than ₹{limits.ARITH_TOL:g}")
    return notes


def _page_of(loc: str) -> int:
    """Page number of an OCR location ("page:<n>" or "p<n>:L<m>"); 0 when it holds none."""
    mt = re.fullmatch(r"page:(\d+)|p(\d+):L\d+", loc)
    return int(mt.group(1) or mt.group(2)) if mt else 0


def _header_text(label: str) -> str:
    return re.sub(r"[^a-z0-9]", "", label.split(":", 1)[-1].lower())


def _side_texts(t: Table, f: str) -> list[str]:
    """Header text found in the column (every layout) and the mapping label, normalised."""
    return [_header_text(t.mapping[f]), re.sub(r"[^a-z0-9]", "", t.headers.get(f, "").lower())]


def run_checks(t: Table) -> list[Check]:
    m = set(t.mapping)
    checks: list[Check] = []

    def add(name, ok, code, where=""):
        checks.append(Check(name, bool(ok), code, "" if ok else where))

    def coverage():
        add("rows_found", len(t.rows) >= 1, "no_rows")
        add("row_coverage", len(t.rows) + t.skipped_rows == t.recipe_rows and not t.uncovered, "rows_dropped")

    ok_req = ("doc_ref" in m and ("supplier_name" in m or "supplier_gstin" in m)
              and "invoice_date" in m and ("spend_value" in m or "taxable" in m))
    add("required_fields", ok_req, "missing_fields")
    if not ok_req:
        coverage()
        return checks
    coverage()

    arith_possible = _arith_possible(m)

    if "spend_value" in m:
        same = "invoice_total" in m and t.mapping["spend_value"] == t.mapping["invoice_total"]
        incl = False
        if not same and "taxable" in m and m & set(_TAX):
            lines = []
            for r in t.rows:
                tax = sum(_num(r.get(f)) for f in _TAX)
                if tax != 0:
                    lines.append(abs(_num(r.get("spend_value")) - (_num(r.get("taxable")) + tax)) <= limits.ARITH_TOL)
            incl = bool(lines) and sum(lines) / len(lines) >= limits.SPEND_TAX_INCL_MAX
        add("spend_not_tax_inclusive", not (same or incl), "spend_includes_tax")

    add("tax_evidence", bool(m & {"taxable", *_TAX}), "no_tax_columns")

    sides = [f for f in ("supplier_name", "supplier_gstin") if f in m]
    bad_side = any(_CUSTOMER.search(x) for f in sides for x in _side_texts(t, f))
    bad_side = bad_side or any("sale" in x for f in ("doc_ref", "transaction_type") if f in m for x in _side_texts(t, f))
    if "transaction_type" in m:
        tt = [_header_text(r.get("transaction_type", "")) for r in t.rows if r.get("transaction_type", "").strip()]
        bad_side = bad_side or (bool(tt) and sum("sale" in v for v in tt) / len(tt) >= 0.5)
    add("purchase_side", not bad_side, "customer_side")

    if any(t.ocr_rows):
        bad = [k for k, v in t.ocr_conf.items()
               if v < (limits.OCR_MIN_MEAN_CONF if k.startswith("page:") else limits.OCR_MIN_CELL_CONF)]
        bad.sort(key=_page_of)  # stable: lowest page first, insertion order within a page
        add("ocr_confidence", not bad, "scan_low_confidence", bad[0] if bad else "")
        if "supplier_gstin" in m:
            gbad = [t.locations[i] for i, v in _gstin_values(t) if t.ocr_rows[i] and not _gstin_ok(v)]
            add("ocr_gstin", not gbad, "scan_gstin_invalid", gbad[0] if gbad else "")
        if arith_possible:
            tbad = [t.locations[idxs[0]] for idxs, g in _arith_docs(t) if t.ocr_rows[idxs[0]] and not g]
            add("ocr_totals", not tbad, "scan_totals_mismatch", tbad[0] if tbad else "")
    return checks
