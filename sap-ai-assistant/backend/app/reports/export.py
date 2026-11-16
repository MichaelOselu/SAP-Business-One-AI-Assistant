"""Report export: CSV and Excel (.xlsx), with no third-party dependency.

The .xlsx file is written directly (zip + XML): a Summary sheet (title, period, KPIs, notes) and one
sheet per table, with real numbers, dates and number formats so Excel can sum, filter and chart them.
CSV cells that start with = + - @ are prefixed with an apostrophe so a spreadsheet never runs them as formulas.
"""
import csv
import io
import re
import zipfile
from datetime import date
from xml.sax.saxutils import escape

from app.reports.engine import parse_date

FORMULA_CHARS = ("=", "+", "-", "@", "\t", "\r")
EPOCH = date(1899, 12, 30)

# style ids in styles.xml below
S_DEFAULT, S_HEADER, S_MONEY, S_INT, S_NUM, S_PCT, S_DATE, S_TITLE, S_BOLD = range(9)
TYPE_STYLE = {"money": S_MONEY, "int": S_INT, "days": S_INT, "num": S_NUM, "pct": S_PCT, "date": S_DATE}
KPI_STYLE = {"money": S_MONEY, "int": S_INT, "days": S_INT, "num": S_NUM, "pct": S_PCT}

_ILLEGAL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def safe_text(v) -> str:
    s = "" if v is None else str(v)
    return "'" + s if s.startswith(FORMULA_CHARS) else s


def filename(report: dict, ext: str, table: int | None = None) -> str:
    base = re.sub(r"[^A-Za-z0-9._-]+", "_", report["id"])
    stamp = (report.get("generated_at") or "")[:10]
    suffix = f"_t{table + 1}" if table is not None else ""
    return f"{base}_{stamp}{suffix}.{ext}"


# ----------------------------------------------------------------------
# CSV
# ----------------------------------------------------------------------
def to_csv(report: dict, table: int = 0) -> str:
    tables = report["tables"]
    if not tables:
        raise ValueError("This report has no table to export.")
    t = tables[table]
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow([safe_text(c["label"]) for c in t["columns"]])
    for r in t["rows"]:
        row = []
        for c in t["columns"]:
            v = r.get(c["key"])
            row.append(v if isinstance(v, (int, float)) and not isinstance(v, bool) else safe_text(v))
        w.writerow(row)
    if t.get("total"):
        w.writerow([v if isinstance(v, (int, float)) else safe_text(v) for v in (t["total"].get(c["key"], "") for c in t["columns"])])
    return "﻿" + buf.getvalue()          # BOM so Excel reads UTF-8 correctly


# ----------------------------------------------------------------------
# XLSX
# ----------------------------------------------------------------------
def _col(n: int) -> str:
    s = ""
    n += 1
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


def _c(ref, value, style=S_DEFAULT):
    if value is None or value == "":
        return f'<c r="{ref}" s="{style}"/>' if style else ""
    if isinstance(value, bool):
        value = "Yes" if value else "No"
    if isinstance(value, (int, float)):
        return f'<c r="{ref}" s="{style}"><v>{repr(float(value)) if isinstance(value, float) else value}</v></c>'
    text = escape(_ILLEGAL.sub("", str(value)))
    return f'<c r="{ref}" s="{style}" t="inlineStr"><is><t xml:space="preserve">{text}</t></is></c>'


def _date_serial(v):
    d = parse_date(v)
    return (d - EPOCH).days if d else None


def _sheet(rows: list[list], widths: list[float], freeze: bool = False) -> str:
    """rows: list of rows; each cell is (value, style) or None."""
    out = []
    for i, row in enumerate(rows, start=1):
        cells = "".join(_c(f"{_col(j)}{i}", *cell) for j, cell in enumerate(row) if cell is not None)
        out.append(f'<row r="{i}">{cells}</row>')
    cols = "".join(f'<col min="{i + 1}" max="{i + 1}" width="{w}" customWidth="1"/>' for i, w in enumerate(widths))
    pane = '<sheetViews><sheetView workbookViewId="0"><pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/></sheetView></sheetViews>' if freeze else ""
    return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            f'{pane}<cols>{cols}</cols><sheetData>{"".join(out)}</sheetData></worksheet>')


def _sheet_name(name: str, used: set) -> str:
    base = re.sub(r"[\[\]:*?/\\]", " ", name).strip()[:28] or "Sheet"
    n, i = base, 2
    while n.lower() in used:
        n = f"{base[:25]} {i}"
        i += 1
    used.add(n.lower())
    return n


STYLES = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
          '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
          '<numFmts count="3"><numFmt numFmtId="164" formatCode="#,##0.00;[Red]-#,##0.00"/><numFmt numFmtId="165" formatCode="0.00&quot;%&quot;"/>'
          '<numFmt numFmtId="166" formatCode="yyyy\\-mm\\-dd"/></numFmts>'
          '<fonts count="4"><font><sz val="11"/><name val="Calibri"/></font><font><b/><sz val="11"/><color rgb="FFFFFFFF"/><name val="Calibri"/></font>'
          '<font><b/><sz val="14"/><name val="Calibri"/></font><font><b/><sz val="11"/><name val="Calibri"/></font></fonts>'
          '<fills count="3"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill>'
          '<fill><patternFill patternType="solid"><fgColor rgb="FF1F4E79"/></patternFill></fill></fills>'
          '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
          '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
          '<cellXfs count="9">'
          '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
          '<xf numFmtId="0" fontId="1" fillId="2" borderId="0" xfId="0" applyFont="1" applyFill="1"/>'
          '<xf numFmtId="164" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/>'
          '<xf numFmtId="3" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/>'
          '<xf numFmtId="4" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/>'
          '<xf numFmtId="165" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/>'
          '<xf numFmtId="166" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/>'
          '<xf numFmtId="0" fontId="2" fillId="0" borderId="0" xfId="0" applyFont="1"/>'
          '<xf numFmtId="0" fontId="3" fillId="0" borderId="0" xfId="0" applyFont="1"/>'
          '</cellXfs><cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles></styleSheet>')


def _fmt_kpi(k):
    v = k["value"]
    if v is None:
        return "n/a", S_DEFAULT
    if k["format"] in KPI_STYLE and isinstance(v, (int, float)):
        return v, KPI_STYLE[k["format"]]
    return str(v), S_DEFAULT


def to_xlsx(report: dict) -> bytes:
    used: set = set()
    sheets = []                                        # (name, xml)

    # Summary sheet
    rows = [[(report["title"], S_TITLE)], [(report["description"], S_DEFAULT)]]
    if report.get("period"):
        rows.append([("Period", S_BOLD), (report["period"]["label"], S_DEFAULT)])
    for k, v in (report.get("params") or {}).items():
        rows.append([(k, S_BOLD), (str(v), S_DEFAULT)])
    rows.append([("Generated (UTC)", S_BOLD), (report.get("generated_at"), S_DEFAULT)])
    rows.append([])
    if report["kpis"]:
        rows.append([("Key figures", S_HEADER), ("Value", S_HEADER), ("Change vs before %", S_HEADER)])
        for k in report["kpis"]:
            v, st = _fmt_kpi(k)
            rows.append([(k["label"], S_DEFAULT), (v, st), (k.get("change_pct"), S_NUM)])
        rows.append([])
    for w in report.get("warnings") or []:
        rows.append([("Warning", S_BOLD), (w, S_DEFAULT)])
    for n in report.get("notes") or []:
        rows.append([("Note", S_BOLD), (n, S_DEFAULT)])
    sheets.append((_sheet_name("Summary", used), _sheet([[c for c in r] if r else [] for r in rows], [34, 26, 20])))

    for t in report["tables"]:
        cols = t["columns"]
        grid = [[(c["label"], S_HEADER) for c in cols]]
        widths = [max(10, min(48, len(c["label"]) + 4)) for c in cols]
        for r in t["rows"]:
            line = []
            for i, c in enumerate(cols):
                v = r.get(c["key"])
                if c["type"] == "date":
                    s = _date_serial(v)
                    line.append((s if s is not None else v, S_DATE if s is not None else S_DEFAULT))
                elif c["type"] in TYPE_STYLE and isinstance(v, (int, float)) and not isinstance(v, bool):
                    line.append((v, TYPE_STYLE[c["type"]]))
                else:
                    line.append((v, S_DEFAULT))
                widths[i] = max(widths[i], min(48, len(str(v if v is not None else "")) + 2))
            grid.append(line)
        if t.get("total"):
            grid.append([(t["total"].get(c["key"]), TYPE_STYLE.get(c["type"], S_BOLD) if isinstance(t["total"].get(c["key"]), (int, float)) else S_BOLD) for c in cols])
        sheets.append((_sheet_name(t["title"], used), _sheet(grid, widths, freeze=True)))

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml",
                   '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                   '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/>'
                   '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
                   '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
                   + "".join(f'<Override PartName="/xl/worksheets/sheet{i}.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
                             for i in range(1, len(sheets) + 1)) + "</Types>")
        z.writestr("_rels/.rels", '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>')
        z.writestr("xl/workbook.xml", '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
                   'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets>'
                   + "".join(f'<sheet name="{escape(n, {chr(34): "&quot;"})}" sheetId="{i}" r:id="rId{i}"/>' for i, (n, _) in enumerate(sheets, start=1)) + "</sheets></workbook>")
        z.writestr("xl/_rels/workbook.xml.rels", '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   + "".join(f'<Relationship Id="rId{i}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet{i}.xml"/>'
                             for i in range(1, len(sheets) + 1))
                   + f'<Relationship Id="rId{len(sheets) + 1}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/></Relationships>')
        z.writestr("xl/styles.xml", STYLES)
        for i, (_, xml) in enumerate(sheets, start=1):
            z.writestr(f"xl/worksheets/sheet{i}.xml", xml)
    return buf.getvalue()
