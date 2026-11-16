"""Turns the Service-Layer-shaped test data into a SQLite database with SAP table/column names,
so the SQL reader can be exercised end to end without SQL Server (mechanics, not real column names)."""
import sqlite3

from app.reports import sqlsource as sq


def _raw(fn, value):
    if fn is None:
        return value
    inv = fn.inverse(value)
    return inv[0] if inv else value


def build_db(tables: dict, local_currency: str = "") -> sqlite3.Connection:
    con = sqlite3.connect(":memory:", check_same_thread=False)
    con.execute("CREATE TABLE OADM (MainCurncy TEXT)")
    con.execute("INSERT INTO OADM VALUES (?)", (local_currency,))
    for entity, spec in sq.SPECS.items():
        data = tables.get(entity, [])
        data = list(data.values()) if isinstance(data, dict) else data
        hcols = list(spec.hmap)
        con.execute(f"CREATE TABLE {spec.table} ({', '.join(hcols)})")
        for ch in spec.children:
            con.execute(f"CREATE TABLE IF NOT EXISTS {ch.table} ({', '.join(ch.cmap)})")
        for rec in data:
            row = {}
            for col, items in spec.hmap.items():
                for sl, fn in items:
                    if sl in rec:
                        row[col] = _raw(fn, rec[sl])
                        break
            con.execute(f"INSERT INTO {spec.table} ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})", list(row.values()))
            for ch in spec.children:
                kids = next((rec[n] for n in ch.collections if rec.get(n)), [])
                for k in kids:
                    crow = {}
                    for col, items in ch.cmap.items():
                        for sl, fn in items:
                            if sl in k:
                                crow[col] = _raw(fn, k[sl])
                                break
                    # the child's join column carries the header's key
                    hj = [c for c, it in spec.hmap.items() if c.lower() == ch.join[1].lower()][0]
                    crow[ch.join[0]] = row.get(hj)
                    con.execute(f"INSERT INTO {ch.table} ({', '.join(crow)}) VALUES ({', '.join('?' * len(crow))})", list(crow.values()))
    con.commit()
    return con


def source_for(tables: dict) -> "sq.SqlSource":
    con = build_db(tables)

    class NoClose:                                # SqlSource closes connections after each read; keep the in-memory DB alive
        def __init__(self, c): self.c = c
        def cursor(self): return self.c.cursor()
        def close(self): pass
    return sq.SqlSource(connect=lambda: NoClose(con), dialect="sqlite")
