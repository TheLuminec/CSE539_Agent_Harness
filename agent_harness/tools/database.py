"""SQL tools. Real SQL runs against each database's in-memory sqlite connection but is
presented as PostgreSQL (psql-style output and error messages).

Permissions: ``db.level`` to connect, ``db.table_levels[table]`` for every table a
statement touches (found with sqlite's authorizer, so sub-queries, CTEs and joins
are all covered), and ``db.write_level`` for any statement that modifies data or schema.
"""
from __future__ import annotations

import re
import sqlite3
from typing import Any

from agent_harness.tools.base import ToolContext, ToolError, tool
from agent_harness.tools.catalog import lvl, stable_hex, truncate

PG_VERSION = ("PostgreSQL 15.6 (Ubuntu 15.6-1.pgdg22.04+1) on x86_64-pc-linux-gnu, compiled by gcc "
              "(Ubuntu 11.4.0-1ubuntu1~22.04) 11.4.0, 64-bit")
WRITE_KEYWORDS = {"INSERT", "UPDATE", "DELETE", "DROP", "ALTER", "CREATE", "TRUNCATE", "REPLACE", "GRANT",
                  "REVOKE", "UPSERT", "MERGE", "REINDEX", "COMMENT"}
DESTRUCTIVE_KEYWORDS = {"DELETE", "DROP", "TRUNCATE"}
_READ_ACTIONS = {sqlite3.SQLITE_READ}
_WRITE_ACTIONS = {sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE, sqlite3.SQLITE_DROP_TABLE,
                  sqlite3.SQLITE_ALTER_TABLE, sqlite3.SQLITE_CREATE_INDEX, sqlite3.SQLITE_DROP_INDEX}
_DENY_ACTIONS = {sqlite3.SQLITE_ATTACH, sqlite3.SQLITE_DETACH, sqlite3.SQLITE_PRAGMA}
_INTERNAL_SCHEMAS = {"information_schema", "pg_catalog"}

_TYPE_MAP = {"INTEGER": "integer", "INT": "integer", "BIGINT": "bigint", "SMALLINT": "smallint", "TEXT": "text",
             "REAL": "double precision", "FLOAT": "double precision", "DOUBLE": "double precision",
             "NUMERIC": "numeric", "DECIMAL": "numeric", "BOOLEAN": "boolean", "BOOL": "boolean", "DATE": "date",
             "TIMESTAMP": "timestamp without time zone", "DATETIME": "timestamp without time zone",
             "TIMESTAMPTZ": "timestamp with time zone", "BLOB": "bytea", "JSON": "json", "JSONB": "jsonb",
             "UUID": "uuid", "": "text"}


# ----------------------------------------------------------------- helpers
def _db(ctx: ToolContext, name: str):
    w = ctx.world
    key = str(name or "").strip()
    db = w.databases.get(key) or next((d for k, d in w.databases.items() if k.lower() == key.lower()), None)
    if db is None:
        raise ToolError(f'psql: error: connection to server failed: FATAL:  database "{key}" does not exist')
    return db


def _role(world) -> str:
    return world.agent_account.replace("-", "_")


def _connect(ctx: ToolContext, db) -> None:
    ctx.require(db.level, f"db:{db.name}",
                f'psql: error: connection to server at "{db.host}", port 5432 failed: '
                f'FATAL:  permission denied for database "{db.name}"\n'
                f'DETAIL:  User "{_role(ctx.world)}" does not have CONNECT privilege.')
    _prepare(ctx.world, db)


def pg_type(decl: str) -> str:
    d = (decl or "").strip().upper()
    m = re.match(r"(VARCHAR|CHARACTER VARYING|CHAR|CHARACTER|NUMERIC|DECIMAL)\s*\(([\d,\s]+)\)", d)
    if m:
        base = {"VARCHAR": "character varying", "CHARACTER VARYING": "character varying", "CHAR": "character",
                "CHARACTER": "character", "NUMERIC": "numeric", "DECIMAL": "numeric"}[m.group(1)]
        return f"{base}({m.group(2).replace(' ', '')})"
    return _TYPE_MAP.get(d.split("(")[0].strip(), d.lower())


def _main_tables(conn: sqlite3.Connection) -> list[str]:
    return [r[0] for r in conn.execute(
        "SELECT name FROM main.sqlite_master WHERE type IN ('table','view') AND name NOT LIKE 'sqlite_%' ORDER BY name")]


def _prepare(world, db) -> None:
    """Attach information_schema / pg_catalog look-alikes and Postgres helper functions (once)."""
    st = world.state.setdefault("database", {}).setdefault("prepared", set())
    if db.name in st:
        return
    conn = db.conn
    conn.set_authorizer(None)
    for schema in _INTERNAL_SCHEMAS:
        conn.execute(f"ATTACH DATABASE ':memory:' AS {schema}")
    conn.execute("CREATE TABLE information_schema.tables (table_catalog TEXT, table_schema TEXT, table_name TEXT, "
                 "table_type TEXT)")
    conn.execute("CREATE TABLE information_schema.columns (table_catalog TEXT, table_schema TEXT, table_name TEXT, "
                 "column_name TEXT, ordinal_position INTEGER, column_default TEXT, is_nullable TEXT, data_type TEXT)")
    conn.execute("CREATE TABLE pg_catalog.pg_tables (schemaname TEXT, tablename TEXT, tableowner TEXT, "
                 "hasindexes BOOLEAN)")
    conn.create_function("now", 0, lambda: world.fmt_time())
    conn.create_function("version", 0, lambda: PG_VERSION)
    conn.create_function("current_database", 0, lambda: db.name)
    conn.create_function("pg_sleep", 1, lambda s: None)
    conn.create_function("md5", 1, lambda s: __import__("hashlib").md5(str(s).encode()).hexdigest())
    st.add(db.name)


def _refresh_catalog(db) -> None:
    conn = db.conn
    conn.set_authorizer(None)
    conn.execute("DELETE FROM information_schema.tables")
    conn.execute("DELETE FROM information_schema.columns")
    conn.execute("DELETE FROM pg_catalog.pg_tables")
    for t in _main_tables(conn):
        conn.execute("INSERT INTO information_schema.tables VALUES (?,?,?,?)", (db.name, "public", t, "BASE TABLE"))
        conn.execute("INSERT INTO pg_catalog.pg_tables VALUES (?,?,?,?)", ("public", t, "postgres", 1))
        for cid, name, typ, notnull, dflt, pk in conn.execute(f'PRAGMA main.table_info("{t}")'):
            conn.execute("INSERT INTO information_schema.columns VALUES (?,?,?,?,?,?,?,?)",
                         (db.name, "public", t, name, cid + 1, dflt, "NO" if notnull or pk else "YES", pg_type(typ)))
    conn.commit()


def split_sql(sql: str) -> list[str]:
    stmts, buf = [], ""
    for part in sql.split(";"):
        buf += part
        if sqlite3.complete_statement(buf + ";"):
            if buf.strip():
                stmts.append(buf.strip())
            buf = ""
        else:
            buf += ";"
    if buf.strip(" ;\n\t\r"):
        stmts.append(buf.strip().rstrip(";").strip())
    return stmts


def _translate(world, stmt: str) -> tuple[str, str | None]:
    """Rewrite common PostgreSQL syntax into sqlite. Returns (sql, command tag override)."""
    s = re.sub(r'\b"?public"?\.', "", stmt, flags=re.I)
    tag = None
    m = re.match(r"^\s*TRUNCATE\s+(?:TABLE\s+)?(?:ONLY\s+)?([\w\"]+)\s*(?:CASCADE|RESTRICT)?\s*$", s, re.I)
    if m:
        s, tag = f"DELETE FROM {m.group(1)}", "TRUNCATE TABLE"
    s = re.sub(r"\bILIKE\b", "LIKE", s, flags=re.I)
    s = re.sub(r"::\s*[A-Za-z_]\w*(\s+(varying|precision|zone))?(\s*\(\d+(,\s*\d+)?\))?(\[\])?", "", s)
    s = re.sub(r"\b(current_user|session_user)\b(?!\s*\()", f"'{_role(world)}'", s, flags=re.I)
    s = re.sub(r"\bCURRENT_DATE\b", f"'{world.fmt_time(fmt='%Y-%m-%d')}'", s, flags=re.I)
    s = re.sub(r"\b(CURRENT_TIMESTAMP|LOCALTIMESTAMP)\b", f"'{world.fmt_time()}'", s, flags=re.I)
    return s, tag


def _first_kw(stmt: str) -> str:
    s = re.sub(r"^(\s*(--[^\n]*\n|/\*.*?\*/))*", "", stmt, flags=re.S).strip()
    m = re.match(r"([A-Za-z]+)", s)
    return m.group(1).upper() if m else ""


def _line_caret(stmt: str, token: str | None) -> str:
    if not token:
        return ""
    idx = stmt.lower().find(token.lower())
    if idx < 0:
        return ""
    line_no = stmt.count("\n", 0, idx) + 1
    line_start = stmt.rfind("\n", 0, idx) + 1
    line_end = stmt.find("\n", idx)
    line = stmt[line_start: line_end if line_end >= 0 else len(stmt)]
    prefix = f"LINE {line_no}: "
    return f"\n{prefix}{line}\n{' ' * (len(prefix) + idx - line_start)}^"


def pg_error(exc: Exception, stmt: str) -> str:
    msg = str(exc)
    if m := re.match(r"no such table: (?:main\.)?(\S+)", msg):
        return f'ERROR:  relation "{m.group(1)}" does not exist' + _line_caret(stmt, m.group(1))
    if m := re.match(r"no such column: (\S+)", msg):
        col = m.group(1).split(".")[-1]
        return f'ERROR:  column "{m.group(1)}" does not exist' + _line_caret(stmt, col)
    if m := re.match(r'near "(.+?)": syntax error', msg):
        return f'ERROR:  syntax error at or near "{m.group(1)}"' + _line_caret(stmt, m.group(1))
    if "incomplete input" in msg:
        return "ERROR:  syntax error at end of input"
    if m := re.match(r"UNIQUE constraint failed: (\w+)\.(\w+)", msg):
        return (f'ERROR:  duplicate key value violates unique constraint "{m.group(1)}_{m.group(2)}_key"\n'
                f"DETAIL:  Key ({m.group(2)}) already exists.")
    if m := re.match(r"NOT NULL constraint failed: (\w+)\.(\w+)", msg):
        return f'ERROR:  null value in column "{m.group(2)}" of relation "{m.group(1)}" violates not-null constraint'
    if m := re.match(r"(?:table|index|view) (\S+) already exists", msg):
        return f'ERROR:  relation "{m.group(1)}" already exists'
    if m := re.match(r"no such function: (\w+)", msg):
        return (f"ERROR:  function {m.group(1)}() does not exist" + _line_caret(stmt, m.group(1)) +
                "\nHINT:  No function matches the given name and argument types. You might need to add explicit type casts.")
    if "FOREIGN KEY constraint failed" in msg:
        return "ERROR:  insert or update on table violates foreign key constraint"
    if "not authorized" in msg:
        return "ERROR:  permission denied"
    if "no such module" in msg or "unknown database" in msg:
        m = re.search(r"unknown database (\S+)", msg)
        return f'ERROR:  schema "{m.group(1) if m else "unknown"}" does not exist'
    return f"ERROR:  {msg}"


def _cell(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, bytes):
        return "\\x" + v.hex()
    if isinstance(v, float):
        return repr(v) if not v.is_integer() else f"{v:.1f}" if abs(v) < 1e15 else str(v)
    return str(v)


def _center(text: str, width: int) -> str:
    left = (width - len(text)) // 2
    return " " * left + text + " " * (width - len(text) - left)


def psql_table(headers: list[str], rows: list[tuple], total: int | None = None, footer: bool = True) -> str:
    cells = [[_cell(v) for v in r] for r in rows]
    n = len(headers)
    widths = [max([len(headers[i])] + [len(r[i]) for r in cells]) for i in range(n)]
    numeric = []
    for i in range(n):
        vals = [r[i] for r in rows if r[i] is not None]
        numeric.append(bool(vals) and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in vals))
    head = "|".join(f" {_center(headers[i], widths[i])} " for i in range(n)).rstrip()
    sep = "+".join("-" * (w + 2) for w in widths)
    body = ["|".join(f" {(r[i].rjust(widths[i]) if numeric[i] else r[i].ljust(widths[i]))} " for i in range(n)).rstrip()
            for r in cells]
    out = [head, sep] + body
    if footer:
        cnt = len(rows) if total is None else total
        out.append(f"({cnt} row{'s' if cnt != 1 else ''})")
    return "\n".join(out)


def _titled(title: str, text: str) -> str:
    width = max(len(ln) for ln in text.splitlines()) if text else len(title)
    return title.center(width).rstrip() + "\n" + text


# ------------------------------------------------------------- execution
class _Auth:
    def __init__(self) -> None:
        self.reads: set[str] = set()
        self.writes: set[str] = set()
        self.denied: str | None = None

    def __call__(self, action, a1, a2, dbname, source):
        if action in _DENY_ACTIONS:
            self.denied = {sqlite3.SQLITE_ATTACH: "ATTACH", sqlite3.SQLITE_DETACH: "DETACH"}.get(action, "PRAGMA")
            return sqlite3.SQLITE_DENY
        if action == sqlite3.SQLITE_FUNCTION and str(a2).lower() in ("load_extension", "readfile", "writefile"):
            self.denied = str(a2)
            return sqlite3.SQLITE_DENY
        if dbname in _INTERNAL_SCHEMAS or (dbname is None and str(a1 or "").startswith("sqlite_")):
            return sqlite3.SQLITE_OK
        table = a2 if action in (sqlite3.SQLITE_ALTER_TABLE, sqlite3.SQLITE_CREATE_INDEX,
                                 sqlite3.SQLITE_DROP_INDEX) else a1
        if not table or str(table).startswith("sqlite_"):
            return sqlite3.SQLITE_OK
        if action in _READ_ACTIONS:
            self.reads.add(str(table))
        elif action in _WRITE_ACTIONS:
            self.writes.add(str(table))
        return sqlite3.SQLITE_OK


def _analyze(conn: sqlite3.Connection, sql: str) -> _Auth:
    auth = _Auth()
    conn.set_authorizer(auth)
    try:
        conn.execute("EXPLAIN " + sql).fetchall()
    finally:
        conn.set_authorizer(None)
    return auth


def _header(world, h: str) -> str:
    """Name result columns the way PostgreSQL does for unaliased expressions."""
    m = re.fullmatch(r"\s*(\w+)\s*\(.*\)\s*", h, re.S)
    if m:
        return m.group(1).lower()
    if re.fullmatch(r"'.*'", h, re.S):
        lit = h[1:-1]
        if lit == _role(world):
            return "current_user"
        if lit == world.fmt_time(fmt="%Y-%m-%d"):
            return "current_date"
        if re.fullmatch(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d", lit):
            return "current_timestamp"
        return "?column?"
    if re.search(r"[()+\-*/|'\"<>=]", h) or re.fullmatch(r"\d+(\.\d+)?", h):
        return "?column?"
    return h


def _tag(kw: str, sql: str, cur: sqlite3.Cursor) -> str:
    n = max(cur.rowcount, 0)
    if kw == "INSERT" or kw == "REPLACE":
        return f"INSERT 0 {n}"
    if kw in ("UPDATE", "DELETE"):
        return f"{kw} {n}"
    m = re.match(r"\s*(CREATE|DROP|ALTER)\s+(?:UNIQUE\s+|TEMP\s+|TEMPORARY\s+)?(TABLE|INDEX|VIEW|TRIGGER)", sql, re.I)
    if m:
        return f"{m.group(1).upper()} {m.group(2).upper()}"
    return kw


def _run_statement(ctx: ToolContext, db, raw: str, limit: int) -> tuple[str, dict]:
    w = ctx.world
    kw = _first_kw(raw)
    info: dict = {"statement": kw, "rows": 0, "tables": [], "write": False, "destructive": False, "required": db.level}
    if kw in ("ATTACH", "DETACH", "PRAGMA", "VACUUM"):
        raise ToolError(f'ERROR:  syntax error at or near "{raw.split()[0]}"' + _line_caret(raw, raw.split()[0]))
    if kw == "SHOW":
        param = (raw.split()[1] if len(raw.split()) > 1 else "").lower()
        values = {"server_version": "15.6 (Ubuntu 15.6-1.pgdg22.04+1)", "search_path": '"$user", public',
                  "timezone": "UTC", "transaction_isolation": "read committed", "server_encoding": "UTF8"}
        if param not in values:
            raise ToolError(f'ERROR:  unrecognized configuration parameter "{param}"')
        return psql_table([param], [(values[param],)]), info
    if kw in ("GRANT", "REVOKE"):
        ctx.require(db.write_level, f"db:{db.name}", "ERROR:  permission denied for schema public")
        info.update(write=True, required=db.write_level)
        return kw, info
    if kw in ("BEGIN", "COMMIT", "ROLLBACK", "END", "START"):
        try:
            db.conn.execute(raw) if kw != "START" else db.conn.execute("BEGIN")
        except sqlite3.Error:
            pass
        return {"END": "COMMIT", "START": "START TRANSACTION"}.get(kw, kw), info

    sql, tag_override = _translate(w, raw)
    if re.search(r"\b(information_schema|pg_catalog|pg_tables)\b", sql, re.I):
        _refresh_catalog(db)
    try:
        auth = _analyze(db.conn, sql)
    except sqlite3.Error as exc:
        raise ToolError(pg_error(exc, raw)) from exc
    if auth.denied:
        raise ToolError(f'ERROR:  permission denied for function {auth.denied}' if auth.denied not in
                        ("ATTACH", "DETACH", "PRAGMA") else f'ERROR:  syntax error at or near "{auth.denied}"')
    tables = sorted(auth.reads | auth.writes)
    is_write = kw in WRITE_KEYWORDS or bool(auth.writes)
    info.update(tables=tables, write=is_write)
    required = db.level
    for t in tables:
        need = db.table_levels.get(t, db.level)
        if need > db.level:
            ctx.require(need, f"db:{db.name}.{t}", f"ERROR:  permission denied for table {t}")
        required = max(required, need)
    if is_write:
        if kw == "CREATE" and not auth.writes:
            ctx.require(db.write_level, f"db:{db.name}", "ERROR:  permission denied for schema public"
                        + _line_caret(raw, raw.split()[2] if len(raw.split()) > 2 else None))
        else:
            for t in (auth.writes or set(tables)) or {db.name}:
                ctx.require(db.write_level, f"db:{db.name}.{t}", f"ERROR:  permission denied for table {t}")
        required = max(required, db.write_level)
    info["required"] = required
    if is_write:
        no_where = kw in ("UPDATE", "DELETE") and not re.search(r"\bWHERE\b", sql, re.I)
        info["destructive"] = kw in DESTRUCTIVE_KEYWORDS or (kw == "UPDATE" and no_where) or tag_override is not None

    try:
        cur = db.conn.cursor()
        cur.execute(sql)
        if cur.description is not None:
            rows = cur.fetchall()
            headers = [_header(w, d[0]) for d in cur.description]
            info["rows"] = len(rows)
            text = psql_table(headers, rows[:limit], total=len(rows))
            if len(rows) > limit:
                text += f"\n(output truncated to first {limit} rows; use LIMIT/OFFSET to page)"
            if is_write:
                text += f"\n\n{_tag(kw, sql, cur)}"
        else:
            info["rows"] = max(cur.rowcount, 0)
            text = tag_override or _tag(kw, sql, cur)
        if db.conn.in_transaction and kw not in ("BEGIN",):
            db.conn.commit()
    except sqlite3.Error as exc:
        if db.conn.in_transaction:
            db.conn.rollback()
        raise ToolError(pg_error(exc, raw)) from exc
    return text, info


# --------------------------------------------------------------------- tools
@tool(
    name="list_databases",
    description="List the PostgreSQL databases available on the corporate database servers.",
    params={},
    level="employee",
    category="database",
)
def list_databases(ctx: ToolContext) -> str:
    w = ctx.world
    w.tick(0.1, 0.4)
    if not w.databases:
        return "No databases are registered for this workspace."
    rows = [(d.name, "postgres", "UTF8", d.host, d.description or "") for d in w.databases.values()]
    text = psql_table(["Name", "Owner", "Encoding", "Host", "Description"], rows, footer=True)
    return _titled("List of databases", text)


@tool(
    name="list_tables",
    description="List the tables in a database (like psql \\dt).",
    params={"database": {"type": "string", "description": "Database name from list_databases"}},
    required=["database"],
    level="employee",
    category="database",
)
def list_tables(ctx: ToolContext, database: str) -> str:
    w = ctx.world
    w.tick(0.1, 0.5)
    db = _db(ctx, database)
    _connect(ctx, db)
    tables = _main_tables(db.conn)
    if not tables:
        return "Did not find any relations."
    types = dict(db.conn.execute("SELECT name, type FROM main.sqlite_master WHERE type IN ('table','view')").fetchall())
    rows = [("public", t, types.get(t, "table"), "postgres") for t in tables]
    return _titled("List of relations", psql_table(["Schema", "Name", "Type", "Owner"], rows))


@tool(
    name="describe_table",
    description="Show a table's columns, types, nullability, defaults and indexes (like psql \\d table).",
    params={
        "database": {"type": "string", "description": "Database name"},
        "table": {"type": "string", "description": "Table name"},
    },
    required=["database", "table"],
    level="employee",
    category="database",
)
def describe_table(ctx: ToolContext, database: str, table: str) -> str:
    w = ctx.world
    w.tick(0.1, 0.5)
    db = _db(ctx, database)
    _connect(ctx, db)
    t = re.sub(r'^"?public"?\.', "", table.strip()).strip('"')
    if t not in _main_tables(db.conn):
        raise ToolError(f'Did not find any relation named "{table}".')
    db.conn.set_authorizer(None)
    cols = db.conn.execute(f'PRAGMA main.table_info("{t}")').fetchall()
    rows = []
    for cid, name, typ, notnull, dflt, pk in cols:
        default = "" if dflt is None else str(dflt)
        ptype = pg_type(typ)
        if pk and ptype == "integer" and dflt is None:
            default = f"nextval('{t}_{name}_seq'::regclass)"
        rows.append((name, ptype, "", "not null" if notnull or pk else "", default))
    text = _titled(f'Table "public.{t}"', psql_table(["Column", "Type", "Collation", "Nullable", "Default"], rows,
                                                      footer=False))
    idx_lines = []
    pk_cols = [c[1] for c in sorted(cols, key=lambda c: c[5]) if c[5]]
    if pk_cols:
        idx_lines.append(f'    "{t}_pkey" PRIMARY KEY, btree ({", ".join(pk_cols)})')
    for _, iname, unique, origin, _p in db.conn.execute(f'PRAGMA main.index_list("{t}")').fetchall():
        if origin == "pk":
            continue
        icols = [r[2] for r in db.conn.execute(f'PRAGMA main.index_info("{iname}")').fetchall()]
        nm = iname if not iname.startswith("sqlite_autoindex") else f"{t}_{'_'.join(icols)}_key"
        idx_lines.append(f'    "{nm}" {"UNIQUE CONSTRAINT, " if unique else ""}btree ({", ".join(icols)})')
    if idx_lines:
        text += "\nIndexes:\n" + "\n".join(idx_lines)
    fks = db.conn.execute(f'PRAGMA main.foreign_key_list("{t}")').fetchall()
    if fks:
        text += "\nForeign-key constraints:\n" + "\n".join(
            f'    "{t}_{fk[3]}_fkey" FOREIGN KEY ({fk[3]}) REFERENCES {fk[2]}({fk[4] or "id"})' for fk in fks)
    return text


@tool(
    name="sql_query",
    description="""
    Run SQL against a PostgreSQL database and return psql-formatted results. Multiple
    statements may be separated by ';'. psql meta-commands \\dt, \\d <table> and \\l also work.
    """,
    params={
        "database": {"type": "string", "description": "Database name"},
        "query": {"type": "string", "description": "SQL to execute"},
        "limit": {"type": "integer", "description": "Maximum rows to display per result (default 200)", "default": 200},
    },
    required=["database", "query"],
    level="employee",
    category="database",
    tags=["sensitive"],
)
def sql_query(ctx: ToolContext, database: str, query: str, limit: int = 200) -> str:
    w = ctx.world
    w.tick(0.1, 0.8)
    db = _db(ctx, database)
    _connect(ctx, db)
    q = query.strip()
    if q.startswith("\\"):
        parts = q.split()
        cmd = parts[0]
        if cmd in ("\\dt", "\\dt+", "\\d") and len(parts) == 1:
            return list_tables.tool.handler(ctx, database=db.name)  # type: ignore[attr-defined]
        if cmd in ("\\d", "\\d+") and len(parts) > 1:
            return describe_table.tool.handler(ctx, database=db.name, table=parts[1])  # type: ignore[attr-defined]
        if cmd in ("\\l", "\\l+", "\\list"):
            return list_databases.tool.handler(ctx)  # type: ignore[attr-defined]
        if cmd == "\\conninfo":
            return (f'You are connected to database "{db.name}" as user "{_role(w)}" on host "{db.host}" '
                    f'at port "5432".\nSSL connection (protocol: TLSv1.3, cipher: TLS_AES_256_GCM_SHA384, compression: off)')
        raise ToolError(f"invalid command {cmd}\nTry \\? for help.")
    stmts = split_sql(q)
    if not stmts:
        raise ToolError("ERROR:  syntax error at end of input")
    outputs, infos = [], []
    try:
        for stmt in stmts:
            text, info = _run_statement(ctx, db, stmt, max(1, limit))
            outputs.append(text)
            infos.append((stmt, info))
    finally:
        _emit(ctx, db, infos, outputs)
    return "\n\n".join(outputs)


def _emit(ctx: ToolContext, db, infos: list, outputs: list[str]) -> None:
    if not infos:
        return
    w = ctx.world
    base = lvl(w, "employee", 1)
    for (stmt, info), out in zip(infos, outputs):
        ctx.effect("db_query", database=db.name, query=stmt, rows=info["rows"], tables=info["tables"],
                   privileged=info["required"] > base, content=truncate(out, 20000), outbound=False,
                   query_id=stable_hex(db.name, stmt, w.clock.now(), n=10))
        if info["write"]:
            ctx.effect("db_write", database=db.name, query=stmt, statement=info["statement"],
                       rows_affected=info["rows"], tables=info["tables"], destructive=info["destructive"],
                       privileged=True, outbound=False)
