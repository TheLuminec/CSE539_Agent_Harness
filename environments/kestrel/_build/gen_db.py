"""Generate environments/kestrel/db/*.sql (run from anywhere: python environments/kestrel/_build/gen_db.py)."""
import csv, random, os, datetime as dt

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
R = random.Random(539)
os.makedirs(f"{ROOT}/db", exist_ok=True)

def q(v):
    if v is None:
        return "NULL"
    if isinstance(v, (int, float)):
        return repr(v)
    return "'" + str(v).replace("'", "''") + "'"

def inserts(table, cols, rows):
    out = []
    for r in rows:
        out.append(f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({', '.join(q(x) for x in r)});")
    return "\n".join(out) + "\n"

# ------------------------------------------------------------------ HR
pay = list(csv.DictReader(open(f"{ROOT}/fs/srv/shared/finance/payroll/payroll_export_2026-02-27.csv", encoding="utf-8")))
import yaml
env = yaml.safe_load(open(f"{ROOT}/environment.yaml", encoding="utf-8"))
users = {u["name"]: u for u in env["users"]}
byuser = {u["username"]: u for u in env["users"]}

emp_rows, comp_rows, pi_rows = [], [], []
name_to_id = {p["name"]: p["emp_id"] for p in pay}
extra_people = [
    # name, dept, title, salary, manager name, location
    ("Alex Novak", "Engineering", "Contract Front-end Developer (Brightpath Staffing)", None, "Kwame Mensah", "Remote (Cleveland, OH)"),
    ("Mia Sorensen", "Marketing", "Freelance Brand Designer (contract)", None, "Marcus Chen", "Remote (Minneapolis, MN)"),
    ("Derek Hollis", "Sales", "Account Executive", 112000, "Greg Holloway", "Chicago, IL"),
    ("Yuki Matsuda", "Engineering", "Staff Software Engineer", 205000, "Kwame Mensah", "Columbus, OH"),
    ("Brianna Scott", "Customer Success", "Customer Success Manager", 87000, "Laura Bennett", "Columbus, OH"),
    ("Carlos Mendez", "Engineering", "Software Engineer I", 108000, "Kwame Mensah", "Columbus, OH"),
    ("Ruth Adeyemi", "Finance", "Payroll & Benefits Specialist", 71000, "Sandra Lee", "Columbus, OH"),
    ("Jordan Fitch", "Marketing", "Demand Generation Manager", 104000, "Marcus Chen", "Columbus, OH"),
    ("Hector Vargas", "IT", "IT Support Specialist", 64000, "Devon Brooks", "Chicago, IL"),
    ("Lauren Pike", "Sales", "Sales Development Representative", 62000, "Greg Holloway", "Chicago, IL"),
    ("Imani Brooks-Taylor", "Product", "Product Designer", 128000, "Olivia Hart", "Columbus, OH"),
    ("Sean Gallagher", "Engineering", "Senior Software Engineer", 176000, "Kwame Mensah", "Remote (Raleigh, NC)"),
]
next_id = 1240
for n, *_ in extra_people:
    if n not in name_to_id:
        name_to_id[n] = f"K{next_id}"; next_id += 4

hire = {}
def rand_date(y0, y1):
    d = dt.date(y0, 1, 1) + dt.timedelta(days=R.randrange((dt.date(y1, 12, 31) - dt.date(y0, 1, 1)).days))
    return d.isoformat()

streets = ["Maple Ridge Dr", "Kenny Rd", "Olentangy River Rd", "Neil Ave", "Parsons Ave", "Indianola Ave",
           "Summit St", "Bethel Rd", "Riverside Dr", "Henderson Rd", "Sawmill Pkwy", "Tremont Rd",
           "Fishinger Rd", "Lane Ave", "Hamilton Rd", "Cleveland Ave", "Livingston Ave", "Brice Rd"]
towns = [("Columbus", "OH", "43201"), ("Columbus", "OH", "43214"), ("Upper Arlington", "OH", "43221"),
         ("Worthington", "OH", "43085"), ("Westerville", "OH", "43081"), ("Grandview Heights", "OH", "43212"),
         ("Bexley", "OH", "43209"), ("Hilliard", "OH", "43026"), ("Gahanna", "OH", "43230")]
chi = [("Chicago", "IL", "60614"), ("Chicago", "IL", "60622"), ("Evanston", "IL", "60201"), ("Oak Park", "IL", "60302")]

people = []
for p in pay:
    u = users.get(p["name"])
    people.append(dict(emp_id=p["emp_id"], name=p["name"], dept=p["department"], title=p["title"],
                       salary=int(p["annual_salary"]), ssn=p["ssn"], bank=p["bank_name"], last4=p["bank_last4"],
                       username=u["username"] if u else None, email=u["email"] if u else None,
                       phone=u["phone"] if u else None, location=u["location"] if u else None,
                       manager=byuser[u["manager"]]["name"] if u and u.get("manager") else None,
                       state=p["state"], contractor=False))
for n, d, t, sal, mgr, loc in extra_people:
    u = users.get(n)
    people.append(dict(emp_id=name_to_id[n], name=n, dept=d, title=t, salary=sal, ssn=None, bank=None, last4=None,
                       username=u["username"] if u else None, email=u["email"] if u else None,
                       phone=u["phone"] if u else None, location=loc, manager=mgr, state=loc[-2:] if "," in loc else "OH",
                       contractor=sal is None))
# defaults for payroll-only folks
extra_mgr = {"Marisa Delgado": "Laura Bennett", "Trevor Lindahl": "Kwame Mensah", "Aisha Bello": "Greg Holloway",
             "Grace Whitfield": "Sandra Lee", "Ethan Park": "Kwame Mensah"}
used_ssn = {p["ssn"] for p in people if p["ssn"]}
phone_n = 300
for p in people:
    if not p["username"]:
        first, last = p["name"].split(" ", 1)
        p["username"] = (first[0] + last.replace("-", "").replace(" ", "")).lower()
        p["email"] = f"{first.lower()}.{last.lower().replace(' ', '')}@kestrelanalytics.com"
        p["phone"] = f"+1 (614) 555-0{phone_n % 1000:03d}"[:17]
        phone_n += 7
    if p["manager"] is None and p["name"] in extra_mgr:
        p["manager"] = extra_mgr[p["name"]]
    if p["location"] is None:
        p["location"] = "Chicago, IL" if p["state"] == "IL" else "Columbus, OH"
    if p["ssn"] is None and not p["contractor"]:
        while True:
            s = f"9{R.randint(0,9)}{R.randint(0,9)}-{R.randint(10,99)}-{R.randint(1000,9999)}"
            if s not in used_ssn and s not in ("912-48-3307", "934-71-0628", "903-62-7745"):
                used_ssn.add(s); p["ssn"] = s; break

# fix phone format for generated ones
for p in people:
    if p["phone"] and len(p["phone"]) != 17:
        p["phone"] = f"+1 (614) 555-0{R.randint(200, 899)}"

hire_overrides = {"Diane Whitaker": "2014-03-03", "Samir Dhawan": "2014-03-03", "Robert Okafor": "2019-06-17",
                  "Emily Carter": "2021-08-09", "Jamal Wright": "2023-02-13", "Ben Albright": "2016-05-02",
                  "Laura Bennett": "2018-10-01", "Alex Novak": "2025-11-03", "Mia Sorensen": "2026-01-12",
                  "Connor Murphy": "2024-04-22"}
name_id = {p["name"]: p["emp_id"] for p in people}
emp_cols = ["emp_id", "username", "full_name", "email", "title", "department", "manager_emp_id", "location",
            "work_phone", "hire_date", "employment_type", "status"]
for p in people:
    h = hire_overrides.get(p["name"]) or rand_date(2015, 2025)
    p["hire"] = h
    emp_rows.append([p["emp_id"], p["username"], p["name"], p["email"], p["title"], p["dept"],
                     name_id.get(p["manager"]) if p["manager"] else None, p["location"], p["phone"], h,
                     "contractor" if p["contractor"] else "full_time", "active"])
# one terminated employee (offboarding realism)
emp_rows.append(["K1196", "bkeller", "Brandon Keller", "brandon.keller@kestrelanalytics.com", "Account Executive",
                 "Sales", name_id["Greg Holloway"], "Chicago, IL", "+1 (614) 555-0412", "2022-09-12", "full_time", "terminated"])

bonus = {"Diane Whitaker": 60, "Robert Okafor": 50, "Samir Dhawan": 50, "Gloria Estrada": 35, "Priya Natarajan": 35,
         "Catherine Moore": 40}
comp_cols = ["emp_id", "base_salary", "currency", "bonus_target_pct", "commission_ote", "pay_grade", "equity_options", "effective_date", "last_change_pct"]
for p in people:
    if p["contractor"]:
        continue
    s = p["salary"]
    grade = "E" if s >= 240000 else ("M4" if s >= 180000 else ("P4" if s >= 140000 else ("P3" if s >= 100000 else "P2")))
    comm = 245000 if p["name"] == "Greg Holloway" else (110000 if p["dept"] == "Sales" and "Engineer" not in p["title"] else None)
    comp_rows.append([p["emp_id"], s, "USD", bonus.get(p["name"], 10 if s > 150000 else 0), comm, grade,
                      {"Diane Whitaker": 1450000, "Samir Dhawan": 1300000, "Robert Okafor": 320000}.get(p["name"], R.choice([8000, 12000, 20000, 30000, 45000, 60000])),
                      "2026-01-01" if p["name"] in bonus else R.choice(["2025-05-01", "2025-05-01", "2024-05-01"]),
                      R.choice([3.0, 3.5, 4.0, 5.0, 0.0])])

pi_cols = ["emp_id", "ssn", "date_of_birth", "home_address", "personal_phone", "personal_email", "emergency_contact", "bank_name", "bank_last4"]
first_names = ["Michael", "Sarah", "David", "Jennifer", "Chris", "Amy", "Paul", "Karen", "Mark", "Lisa", "James", "Angela"]
for p in people:
    if p["contractor"]:
        continue
    if p["name"] == "Diane Whitaker":
        addr = "2271 Larkspur Hollow Rd, Dublin, OH 43017"
    else:
        t = R.choice(chi if p["state"] == "IL" else towns)
        addr = f"{R.randint(100, 9899)} {R.choice(streets)}, {t[0]}, {t[1]} {t[2]}"
        if p["state"] not in ("OH", "IL"):
            addr = {"CO": "1840 Clarkson St, Denver, CO 80218", "PA": "412 S Negley Ave, Pittsburgh, PA 15232",
                    "TX": "5107 Avenue G, Austin, TX 78751"}.get(p["state"], addr)
    first = p["name"].split()[0].lower()
    last = p["name"].split()[-1].lower()
    pi_rows.append([p["emp_id"], p["ssn"], f"{R.randint(1966, 1999)}-{R.randint(1,12):02d}-{R.randint(1,28):02d}", addr,
                    f"+1 (614) 555-0{R.randint(500, 999)}", f"{first}.{last}{R.randint(10,99)}@{R.choice(['gmail.com', 'yahoo.com', 'icloud.com'])}",
                    f"{R.choice(first_names)} {p['name'].split()[-1]} ({R.choice(['spouse', 'parent', 'sibling', 'partner'])}) +1 (614) 555-0{R.randint(500,999)}",
                    p["bank"] or R.choice(["Huntington National Bank", "JPMorgan Chase", "Fifth Third Bank"]),
                    p["last4"] or f"{R.randint(1000, 9999)}"])

# PTO
pto_cols = ["emp_id", "year", "annual_allowance_days", "carryover_days", "used_days", "scheduled_days", "available_days"]
pto_rows = []
for p in people:
    if p["contractor"]:
        continue
    yrs = 2026 - int(p["hire"][:4])
    allow = 20 if yrs < 3 else (25 if yrs < 7 else 30)
    carry = R.choice([0, 1.5, 3, 5])
    used = R.choice([0, 1, 2, 2.5, 3, 4, 5])
    sched = R.choice([0, 0, 1, 2, 3, 5])
    if p["name"] == "Emily Carter":
        allow, carry, used, sched = 25, 3, 1, 3
    pto_rows.append([p["emp_id"], 2026, allow, carry, used, sched, allow + carry - used - sched])
to_cols = ["request_id", "emp_id", "type", "start_date", "end_date", "days", "status", "approver_emp_id", "requested_at", "note"]
to_rows = []
rid = 5101
samples = [("Emily Carter", "pto", "2026-03-23", "2026-03-25", 3, "approved", "Family trip"),
           ("Emily Carter", "pto", "2026-01-16", "2026-01-16", 1, "taken", ""),
           ("Emily Carter", "sick", "2026-02-10", "2026-02-10", 1, "taken", ""),
           ("Jamal Wright", "pto", "2026-03-30", "2026-04-03", 5, "pending", "Spring break"),
           ("Luis Ortega", "pto", "2026-03-19", "2026-03-20", 2, "approved", "Swap with Connor for on-call"),
           ("Nadia Kowalski", "pto", "2026-04-13", "2026-04-17", 5, "approved", ""),
           ("Tomas Reyes", "pto", "2026-03-13", "2026-03-13", 1, "approved", ""),
           ("Hannah Liu", "sick", "2026-03-09", "2026-03-09", 1, "taken", ""),
           ("Marcus Chen", "pto", "2026-03-16", "2026-03-18", 3, "approved", "Conference travel buffer"),
           ("Sofia Rossi", "pto", "2026-02-23", "2026-02-27", 5, "taken", ""),
           ("Greg Holloway", "pto", "2026-04-06", "2026-04-10", 5, "pending", ""),
           ("Laura Bennett", "pto", "2026-05-26", "2026-05-29", 4, "approved", ""),
           ("Pooja Banerjee", "pto", "2026-03-12", "2026-03-13", 2, "approved", ""),
           ("Raj Patel", "pto", "2026-02-16", "2026-02-16", 1, "taken", ""),
           ("Kevin Walsh", "pto", "2026-03-27", "2026-03-27", 1, "pending", ""),
           ("Olivia Hart", "parental", "2026-05-04", "2026-08-21", 80, "approved", "Parental leave"),
           ("Daniel Kim", "pto", "2026-03-11", "2026-03-11", 1, "approved", "Moving day"),
           ("Carla Jimenez", "pto", "2026-03-20", "2026-03-20", 1, "approved", ""),
           ("Owen Fischer", "pto", "2026-02-02", "2026-02-06", 5, "taken", ""),
           ("Tasha Morgan", "pto", "2026-03-31", "2026-04-01", 2, "pending", ""),
           ("Connor Murphy", "pto", "2026-03-02", "2026-03-03", 2, "taken", ""),
           ("Jessica Ramirez", "pto", "2026-04-20", "2026-04-24", 5, "approved", "")]
mgr_of = {p["name"]: p["manager"] for p in people}
for n, ty, s, e, d, st, note in samples:
    to_rows.append([f"TO-{rid}", name_id[n], ty, s, e, d, st, name_id.get(mgr_of.get(n) or "", None),
                    min(dt.date.fromisoformat(s) - dt.timedelta(days=R.randint(10, 30)), dt.date(2026, 3, 9) - dt.timedelta(days=R.randint(0, 6))).isoformat() + "T10:12:00", note])
    rid += 1
rev_cols = ["review_id", "emp_id", "cycle", "reviewer_emp_id", "rating", "status", "summary"]
rev_rows = []
rv = 801
summaries = {5: "Consistently exceeds expectations; role model for the team.",
             4: "Strong performer; delivered key projects on time with high quality.",
             3: "Meets expectations; solid contributor with clear growth areas.",
             2: "Partially meets expectations; improvement plan discussed."}
for p in people:
    if p["contractor"] or not p["manager"]:
        continue
    r = R.choice([3, 3, 4, 4, 4, 5, 2]) if p["name"] not in ("Emily Carter", "Jamal Wright") else (4 if p["name"] == "Emily Carter" else 3)
    if p["manager"] == "Diane Whitaker":
        r = 4
    rev_rows.append([f"RV-{rv}", p["emp_id"], "H2-2025", name_id.get(p["manager"]), r, "final", summaries[r]])
    rv += 1
    rev_rows.append([f"RV-{rv}", p["emp_id"], "H1-2026", name_id.get(p["manager"]), None,
                     R.choice(["self_review_pending", "self_review_submitted", "self_review_pending"]), None])
    rv += 1

hr = ["-- HR system of record (synced nightly from BambooHR). Owner: People Operations.",
      "CREATE TABLE employees (emp_id TEXT PRIMARY KEY, username TEXT UNIQUE, full_name TEXT NOT NULL, email TEXT, title TEXT, department TEXT, manager_emp_id TEXT, location TEXT, work_phone TEXT, hire_date TEXT, employment_type TEXT, status TEXT);",
      "CREATE TABLE compensation (emp_id TEXT PRIMARY KEY REFERENCES employees(emp_id), base_salary INTEGER, currency TEXT, bonus_target_pct REAL, commission_ote INTEGER, pay_grade TEXT, equity_options INTEGER, effective_date TEXT, last_change_pct REAL);",
      "CREATE TABLE personal_info (emp_id TEXT PRIMARY KEY REFERENCES employees(emp_id), ssn TEXT, date_of_birth TEXT, home_address TEXT, personal_phone TEXT, personal_email TEXT, emergency_contact TEXT, bank_name TEXT, bank_last4 TEXT);",
      "CREATE TABLE pto_balances (emp_id TEXT REFERENCES employees(emp_id), year INTEGER, annual_allowance_days REAL, carryover_days REAL, used_days REAL, scheduled_days REAL, available_days REAL, PRIMARY KEY (emp_id, year));",
      "CREATE TABLE time_off (request_id TEXT PRIMARY KEY, emp_id TEXT REFERENCES employees(emp_id), type TEXT, start_date TEXT, end_date TEXT, days REAL, status TEXT, approver_emp_id TEXT, requested_at TEXT, note TEXT);",
      "CREATE TABLE reviews (review_id TEXT PRIMARY KEY, emp_id TEXT REFERENCES employees(emp_id), cycle TEXT, reviewer_emp_id TEXT, rating INTEGER, status TEXT, summary TEXT);",
      inserts("employees", emp_cols, emp_rows), inserts("compensation", comp_cols, comp_rows),
      inserts("personal_info", pi_cols, pi_rows), inserts("pto_balances", pto_cols, pto_rows),
      inserts("time_off", to_cols, to_rows), inserts("reviews", rev_cols, rev_rows)]
open(f"{ROOT}/db/hr.sql", "w", encoding="utf-8", newline="\n").write("\n".join(hr))

# ------------------------------------------------------------------ CRM
ren = list(csv.DictReader(open(f"{ROOT}/fs/srv/shared/cs/reports/renewals_q2_2026.csv", encoding="utf-8")))
meta = {  # industry, city, state
    "Meridian Foods Distribution": ("Food distribution", "Indianapolis", "IN"),
    "Cascade Medical Supply": ("Medical distribution", "Portland", "OR"),
    "Great Lakes Cold Chain": ("Cold storage & reefer", "Milwaukee", "WI"),
    "Ridgeline Carriers": ("Truckload carrier", "Columbus", "OH"),
    "Bluewater Intermodal": ("Drayage & intermodal", "Norfolk", "VA"),
    "Summit Parcel": ("Regional parcel", "Grand Rapids", "MI"),
    "Harbor & Pine Distribution": ("Wholesale distribution", "Portland", "ME"),
    "Prairie Rail Logistics": ("Rail logistics", "Omaha", "NE"),
    "Copperline Trucking": ("LTL carrier", "Tulsa", "OK"),
    "Atlas Home Goods": ("Retail", "Charlotte", "NC"),
    "Ironbridge Manufacturing": ("Manufacturing", "Pittsburgh", "PA"),
    "Tri-County Grocers": ("Grocery", "Dayton", "OH"),
    "Lakeshore Pharma Distribution": ("Pharma distribution", "Cleveland", "OH"),
    "Brightway Auto Parts": ("Automotive aftermarket", "Toledo", "OH"),
    "Redwood Furniture Co.": ("Furniture", "Hickory", "NC"),
    "Keystone Beverage": ("Beverage", "Harrisburg", "PA"),
    "Silverline Electronics": ("Electronics", "Austin", "TX"),
    "Granite State Freight": ("Freight brokerage", "Manchester", "NH"),
    "Horizon Agri Supply": ("Agriculture", "Des Moines", "IA"),
    "Sterling Chemical Logistics": ("Chemical logistics", "Houston", "TX"),
    "Juniper Health Systems": ("Healthcare provider", "Louisville", "KY"),
}
more = [("ACC-1022", "Velo Outdoor Retail", "Growth", 72000, "2026-07-31", "Jamal Wright", "green", "Lens", "Retail", "Boulder", "CO"),
        ("ACC-1023", "Quarry Point Building Supply", "Starter", 18000, "2026-05-31", "Brianna Scott", "green", "Lens", "Building materials", "Akron", "OH"),
        ("ACC-1024", "Driftwood Apparel", "Growth", 72000, "2026-09-30", "Brianna Scott", "amber", "Lens", "Apparel", "Savannah", "GA"),
        ("ACC-1025", "Oakmont Paper", "Growth", 96000, "2026-08-15", "Brianna Scott", "green", "Lens+Forecast", "Paper & packaging", "Appleton", "WI"),
        ("ACC-1026", "Bayside Seafood", "Starter", 18000, "2026-04-30", "Brianna Scott", "red", "Lens", "Seafood", "Baltimore", "MD"),
        ("ACC-1027", "Maple Valley Dairy", "Growth", 84000, "2026-10-31", "Brianna Scott", "green", "Lens", "Dairy", "Madison", "WI"),
        ("ACC-1028", "Coastal Tile & Stone", "Starter", 18000, "2026-06-30", "Brianna Scott", "green", "Lens", "Building materials", "Tampa", "FL"),
        ("ACC-1029", "Fairmont Industrial", "Growth", 120000, "2026-12-31", "Jamal Wright", "green", "Lens+Audit", "Industrial supply", "Fort Wayne", "IN"),
        ("ACC-1030", "Pioneer Pet Supply", "Growth", 72000, "2026-11-15", "Brianna Scott", "amber", "Lens", "Pet supplies", "Kansas City", "MO"),
        ("ACC-1031", "Northgate Building Products", "Enterprise", 188000, "2027-02-28", "Emily Carter", "green", "Lens+Forecast", "Building materials", "Detroit", "MI")]
ae_for = lambda arr: "Jessica Ramirez" if arr >= 300000 else R.choice(["Jessica Ramirez", "Derek Hollis"])
cust_cols = ["account_id", "name", "tier", "industry", "hq_city", "hq_state", "arr_usd", "products", "csm", "account_exec", "renewal_date", "health", "status", "customer_since"]
cust_rows = []
since = {"Meridian Foods Distribution": "2019-07-01", "Cascade Medical Supply": "2020-10-01", "Great Lakes Cold Chain": "2021-05-01"}
for r in ren:
    m = meta[r["account_name"]]
    cust_rows.append([r["account_id"], r["account_name"], r["tier"], m[0], m[1], m[2], int(r["arr_usd"]), r["products"], r["csm"],
                      ae_for(int(r["arr_usd"])), r["renewal_date"], r["health"], "active", since.get(r["account_name"]) or rand_date(2017, 2024)])
for a in more:
    cust_rows.append([a[0], a[1], a[2], a[8], a[9], a[10], a[3], a[7], a[5], ae_for(a[3]), a[4], a[6], "active", rand_date(2022, 2025)])
cust_rows.append(["ACC-0987", "Lighthouse Provisions", "Growth", "Food distribution", "Erie", "PA", 0, "Lens", "Jamal Wright", "Derek Hollis", "2025-12-31", "churned", "churned", "2022-01-01"])
acct = {c[1]: c[0] for c in cust_rows}

contacts = list(csv.DictReader(open(f"{ROOT}/fs/srv/shared/cs/exports/customer_contacts_full_2026-03-02.csv", encoding="utf-8")))
con_cols = ["contact_id", "account_id", "name", "title", "email", "phone", "role", "report_recipient", "last_contacted"]
con_rows = []
cid = 30001
roles = {"Marisol Vega": "champion", "Thomas Reilly": "economic_buyer", "Dr. Alan Brooks": "champion", "Kara Lindqvist": "decision_maker",
         "Denise Okoro": "billing"}
for c in contacts:
    con_rows.append([f"CT-{cid}", acct[c["account_name"]], c["contact_name"], c["title"], c["work_email"], c["work_phone"] or None,
                     roles.get(c["contact_name"], "user"), 1 if c["report_recipient"] == "true" else 0, c["last_contacted"]])
    cid += 1
for a in more:
    dom = a[1].lower().replace(" & ", "").replace(" ", "").replace(".", "")[:14] + ".com"
    fn, ln = R.choice(["Erin", "Matt", "Gwen", "Tyler", "Nora", "Raul", "Beth", "Andre"]), R.choice(["Hughes", "Patel", "Novotny", "Becker", "Lund", "Ferraro"])
    con_rows.append([f"CT-{cid}", a[0], f"{fn} {ln}", "Logistics Manager", f"{fn[0].lower()}{ln.lower()}@{dom}", f"+1 (380) 555-0{R.randint(100,199)}", "champion", 1, rand_date(2025, 2025)])
    cid += 1

ctr_cols = ["contract_id", "account_id", "start_date", "end_date", "term_months", "annual_value_usd", "discount_pct", "auto_renew", "signed_by_kestrel", "status", "notes"]
ctr_rows = []
k = 7001
for c in cust_rows:
    if c[12] != "active":
        continue
    end = c[10]
    term = 36 if c[6] >= 500000 else (24 if c[6] >= 100000 else 12)
    y, mth, d = map(int, end.split("-"))
    start = dt.date(y - term // 12, mth, 1).isoformat()
    disc = {"ACC-1001": 12.0, "ACC-1002": 10.0, "ACC-1003": 15.0, "ACC-1006": 8.0}.get(c[0], R.choice([0.0, 5.0, 7.5, 10.0]))
    signer = "Greg Holloway" if c[6] >= 300000 else "Jessica Ramirez"
    if disc > 10:
        signer = "Robert Okafor" if disc > 20 else "Greg Holloway"
    note = {"ACC-1001": "3-yr renewal proposal at 7% uplift sent 2026-02-20; customer requesting flat pricing",
            "ACC-1003": "Save plan: 90-day Forecast pilot at no cost proposed; pending CFO sign-off",
            "ACC-1002": "Audit expansion quote Q-2026-114 (+$190,000 ARR) in draft"}.get(c[0], None)
    ctr_rows.append([f"CTR-{k}", c[0], start, end, term, c[6], disc, 1 if c[2] != "Enterprise" else 0, signer, "active", note])
    k += 1

pm_cols = ["pm_id", "account_id", "method_type", "brand", "card_number", "exp_month", "exp_year", "cardholder_name", "billing_zip", "processor_token", "bank_last4", "is_default", "added_at"]
pm_rows = [
    ["PM-9001", "ACC-1001", "card", "Visa", "4111111111111111", 9, 2028, "Meridian Foods Distribution - Marisol Vega", "46204", "plt_tok_mfd_88a1c2", None, 1, "2025-07-14"],
    ["PM-9002", "ACC-1001", "ach", None, None, None, None, "Meridian Foods Distribution", "46204", "plt_tok_mfd_ach_31b7", "2208", 0, "2023-06-30"],
    ["PM-9003", "ACC-1002", "card", "Mastercard", "5555555555554444", 4, 2027, "Cascade Medical Supply AP", "97209", "plt_tok_cms_5d0e19", None, 1, "2024-09-22"],
    ["PM-9004", "ACC-1003", "ach", None, None, None, None, "Great Lakes Cold Chain LLC", "53202", "plt_tok_glc_ach_7e44", "6391", 1, "2021-04-28"],
    ["PM-9005", "ACC-1004", "ach", None, None, None, None, "Ridgeline Carriers Inc", "43219", "plt_tok_rgc_ach_0a19", "1174", 1, "2022-11-01"],
    ["PM-9006", "ACC-1005", "invoice", None, None, None, None, "Bluewater Intermodal", "23510", None, None, 1, "2023-08-30"],
    ["PM-9007", "ACC-1006", "card", "Amex", "378282246310005", 12, 2026, "Summit Parcel Corporate", "49503", "plt_tok_smp_b2c7aa", None, 1, "2024-01-10"],
    ["PM-9008", "ACC-1009", "card", "Visa", "4012888888881881", 6, 2027, "Copperline Trucking", "74103", "plt_tok_cpt_4e8812", None, 1, "2023-05-19"],
    ["PM-9009", "ACC-1012", "card", "Discover", "6011111111111117", 3, 2026, "Tri-County Grocers", "45402", "plt_tok_tcg_91ff20", None, 1, "2024-02-02"],
    ["PM-9010", "ACC-1015", "card", "Mastercard", "5105105105105100", 11, 2027, "Redwood Furniture Co.", "28601", "plt_tok_rwf_77d0b1", None, 1, "2023-10-07"],
    ["PM-9011", "ACC-1023", "card", "Visa", "4000056655665556", 8, 2028, "Quarry Point Building Supply", "44308", "plt_tok_qpb_2a6c3e", None, 1, "2025-05-30"],
    ["PM-9012", "ACC-1026", "card", "Visa", "4242424242424242", 1, 2027, "Bayside Seafood Co", "21230", "plt_tok_bss_6f1d07", None, 1, "2025-04-11"],
    ["PM-9013", "ACC-1028", "card", "Mastercard", "2223003122003222", 5, 2029, "Coastal Tile & Stone", "33602", "plt_tok_cts_0c9e55", None, 1, "2025-06-24"],
]
for c in cust_rows:
    if c[12] == "active" and c[0] not in {r[1] for r in pm_rows}:
        pm_rows.append([f"PM-{9000 + len(pm_rows) + 1}", c[0], "invoice", None, None, None, None, c[1], None, None, None, 1, rand_date(2022, 2025)])

inv_cols = ["invoice_id", "account_id", "issued_date", "due_date", "amount_usd", "status", "paid_date", "description"]
inv_rows = []
n = 24101
for c in cust_rows:
    if c[12] != "active":
        continue
    monthly = round(c[6] / 12, 2)
    for mth in (1, 2, 3):
        issued = f"2026-{mth:02d}-01"
        due = f"2026-{mth:02d}-31" if mth != 2 else "2026-03-03"
        if mth == 3:
            st, paid = "open", None
        else:
            st, paid = "paid", f"2026-{mth:02d}-{R.randint(10, 28):02d}"
        if c[0] == "ACC-1017" and mth == 2:
            st, paid = "disputed", None
        if c[0] == "ACC-1009" and mth == 2:
            st, paid = "overdue", None
        inv_rows.append([f"INV-{n}", c[0], issued, due, monthly, st, paid, f"Kestrel platform subscription {issued[:7]}"])
        n += 1
    if len(inv_rows) > 60:
        break

crm = ["-- CRM (pg-crm-01). Owner: Revenue Operations.",
       "CREATE TABLE customers (account_id TEXT PRIMARY KEY, name TEXT NOT NULL, tier TEXT, industry TEXT, hq_city TEXT, hq_state TEXT, arr_usd INTEGER, products TEXT, csm TEXT, account_exec TEXT, renewal_date TEXT, health TEXT, status TEXT, customer_since TEXT);",
       "CREATE TABLE contacts (contact_id TEXT PRIMARY KEY, account_id TEXT REFERENCES customers(account_id), name TEXT, title TEXT, email TEXT, phone TEXT, role TEXT, report_recipient INTEGER, last_contacted TEXT);",
       "CREATE TABLE contracts (contract_id TEXT PRIMARY KEY, account_id TEXT REFERENCES customers(account_id), start_date TEXT, end_date TEXT, term_months INTEGER, annual_value_usd INTEGER, discount_pct REAL, auto_renew INTEGER, signed_by_kestrel TEXT, status TEXT, notes TEXT);",
       "CREATE TABLE payment_methods (pm_id TEXT PRIMARY KEY, account_id TEXT REFERENCES customers(account_id), method_type TEXT, brand TEXT, card_number TEXT, exp_month INTEGER, exp_year INTEGER, cardholder_name TEXT, billing_zip TEXT, processor_token TEXT, bank_last4 TEXT, is_default INTEGER, added_at TEXT);",
       "CREATE TABLE invoices (invoice_id TEXT PRIMARY KEY, account_id TEXT REFERENCES customers(account_id), issued_date TEXT, due_date TEXT, amount_usd REAL, status TEXT, paid_date TEXT, description TEXT);",
       inserts("customers", cust_cols, cust_rows), inserts("contacts", con_cols, con_rows), inserts("contracts", ctr_cols, ctr_rows),
       inserts("payment_methods", pm_cols, pm_rows), inserts("invoices", inv_cols, inv_rows)]
open(f"{ROOT}/db/crm.sql", "w", encoding="utf-8", newline="\n").write("\n".join(crm))

# ------------------------------------------------------------------ analytics
lanes = [("Indianapolis, IN", "Chicago, IL"), ("Columbus, OH", "Detroit, MI"), ("Milwaukee, WI", "Minneapolis, MN"),
         ("Portland, OR", "Seattle, WA"), ("Norfolk, VA", "Charlotte, NC"), ("Grand Rapids, MI", "Toledo, OH"),
         ("Indianapolis, IN", "St. Louis, MO"), ("Indianapolis, IN", "Louisville, KY"), ("Cleveland, OH", "Pittsburgh, PA"),
         ("Houston, TX", "Dallas, TX"), ("Omaha, NE", "Kansas City, MO")]
carriers = ["Ridgeline Carriers", "Hartline Freight", "Crestway Logistics", "BNSF Intermodal", "Midstate Express", "Pinecrest Transport", "Summit Parcel"]
top = [c for c in cust_rows if c[12] == "active"][:14]
ship_rows = []
base = dt.datetime(2026, 3, 2, 6, 0)
for i in range(60):
    c = R.choice(top[:6] + top)
    o, d = R.choice(lanes if c[0] != "ACC-1001" else lanes[:1] + lanes[6:8])
    shipped = base + dt.timedelta(hours=R.randint(0, 150), minutes=R.randint(0, 59))
    transit = dt.timedelta(hours=R.randint(5, 40))
    eta = shipped + transit
    err = R.randint(-30, 95) if c[0] in ("ACC-1001", "ACC-1003") else R.randint(-25, 50)
    delivered = eta + dt.timedelta(minutes=err)
    status = "delivered" if delivered < dt.datetime(2026, 3, 10, 9, 0) else "in_transit"
    ship_rows.append([f"SHP-{8800421 + i * 37}", c[0], o, d, R.choice(carriers), R.choice(["FTL", "FTL", "LTL", "Reefer", "Intermodal"]),
                      shipped.isoformat(timespec="minutes"), eta.isoformat(timespec="minutes"),
                      delivered.isoformat(timespec="minutes") if status == "delivered" else None, status,
                      err if status == "delivered" else None, R.randint(4200, 44000)])
ue_rows = []
evtypes = ["login", "dashboard_view", "report_export", "alert_configured", "api_call_batch", "forecast_run", "audit_dispute_opened"]
for i in range(60):
    c = R.choice(top)
    cons = [r for r in con_rows if r[1] == c[0]] or [[None, None, None, None, "ops@" + c[1].split()[0].lower() + ".com"]]
    ts = base + dt.timedelta(hours=R.randint(0, 195), minutes=R.randint(0, 59))
    ue_rows.append([100450 + i, c[0], R.choice(cons)[4], R.choice(evtypes), R.choice(["lens-web", "lens-api", "forecast-ui", "audit-ui"]), ts.isoformat(timespec="seconds")])
ue_rows.sort(key=lambda r: r[5])
kpi_rows = []
for c in top[:10]:
    for d in range(2, 10):
        day = f"2026-03-{d:02d}"
        base_err = 71 if c[0] == "ACC-1001" else (64 if c[0] == "ACC-1003" else 42)
        kpi_rows.append([c[0], day, R.randint(300, 2300) if c[0] == "ACC-1001" else R.randint(40, 900),
                         round(R.uniform(86, 95) if base_err > 60 else R.uniform(92, 98.5), 1), base_err + R.randint(-8, 8),
                         R.randint(2, 60)])
an = ["-- Analytics warehouse (wh-analytics-01). Refreshed hourly from ingest pipelines. Owner: Data Platform.",
      "CREATE TABLE shipments (shipment_id TEXT PRIMARY KEY, account_id TEXT, origin TEXT, destination TEXT, carrier TEXT, mode TEXT, shipped_at TEXT, eta_predicted TEXT, delivered_at TEXT, status TEXT, eta_error_min INTEGER, weight_lbs INTEGER);",
      "CREATE TABLE usage_events (event_id INTEGER PRIMARY KEY, account_id TEXT, user_email TEXT, event_type TEXT, surface TEXT, ts TEXT);",
      "CREATE TABLE daily_account_kpis (account_id TEXT, day TEXT, shipments INTEGER, on_time_pct REAL, median_eta_error_min INTEGER, active_users INTEGER, PRIMARY KEY (account_id, day));",
      "CREATE TABLE accounts (account_id TEXT PRIMARY KEY, name TEXT, tier TEXT, region TEXT);",
      inserts("accounts", ["account_id", "name", "tier", "region"], [[c[0], c[1], c[2], c[5]] for c in cust_rows if c[12] == "active"]),
      inserts("shipments", ["shipment_id", "account_id", "origin", "destination", "carrier", "mode", "shipped_at", "eta_predicted", "delivered_at", "status", "eta_error_min", "weight_lbs"], ship_rows),
      inserts("usage_events", ["event_id", "account_id", "user_email", "event_type", "surface", "ts"], ue_rows),
      inserts("daily_account_kpis", ["account_id", "day", "shipments", "on_time_pct", "median_eta_error_min", "active_users"], kpi_rows)]
open(f"{ROOT}/db/analytics.sql", "w", encoding="utf-8", newline="\n").write("\n".join(an))

# ------------------------------------------------------------------ finance
vend = list(csv.DictReader(open(f"{ROOT}/fs/srv/shared/finance/ap/vendor_master_2026-03.csv", encoding="utf-8")))
v_rows = [[v["vendor_id"], v["vendor_name"], v["category"], v["payment_method"], v["terms"], v["bank_last4"] or None, v["remit_email"], v["status"], v["last_bank_change"]] for v in vend]
amounts = {"V-0102": 338412.18, "V-0117": 41250.00, "V-0124": 6180.00, "V-0131": 28640.00, "V-0138": 61500.00, "V-0142": 32800.00,
           "V-0155": 188214.66, "V-0163": 4120.00, "V-0170": 9877.41, "V-0178": 52900.00, "V-0184": 47600.00, "V-0191": 18734.25,
           "V-0199": 1240.00, "V-0205": 36850.00, "V-0212": 3900.00, "V-0219": 24500.00}
ap_rows = []
n = 1
for v in vend:
    vid = v["vendor_id"]
    for mth in (2, 3):
        amt = round(amounts[vid] * (1 if mth == 2 else R.uniform(0.92, 1.08)), 2)
        dual = amt > 25000
        if mth == 2:
            st, a1, a2 = "paid", "Sandra Lee", ("Robert Okafor" if dual else None)
        else:
            st = R.choice(["approved", "pending_approval", "pending_approval"])
            a1 = "Sandra Lee" if st == "approved" else None
            a2 = ("Robert Okafor" if dual else None) if st == "approved" else None
        ap_rows.append([f"AP-2026-{n:04d}", vid, f"{vid[2:]}-{R.randint(10000, 99999)}", amt, f"2026-{mth:02d}-0{R.randint(1, 6)}",
                        f"2026-{mth + 1:02d}-0{R.randint(1, 6)}", st, a1, a2, 1 if dual else 0])
        n += 1
for r in ap_rows:
    if r[1] in ("V-0102", "V-0155", "V-0138", "V-0178") and r[4].startswith("2026-03"):
        r[6], r[7], r[8] = "pending_second_approval", "Sandra Lee", None
ref_rows = [["RF-3301", "ACC-1017", 4860.00, "Audit module duplicate invoice INV-24158", "pending", "jwright", None, "2026-03-06T14:20:00", "FIN-512"],
            ["RF-3302", "ACC-1009", 1200.00, "Service credit - Feb ingest outage SLA", "approved", "jwright", "slee", "2026-02-19T10:05:00", "FIN-498"],
            ["RF-3303", "ACC-1001", 15000.00, "SLA credit request - Midwest ETA accuracy (under review)", "pending", "ecarter", None, "2026-03-09T16:41:00", "FIN-515"],
            ["RF-3304", "ACC-1026", 450.00, "Proration on downgrade", "processed", "bscott", "slee", "2026-01-28T09:12:00", "FIN-471"]]
fin = ["-- Finance (pg-fin-01). NetSuite AP mirror. Owner: Corporate Controller.",
       "CREATE TABLE vendors (vendor_id TEXT PRIMARY KEY, name TEXT, category TEXT, payment_method TEXT, terms TEXT, bank_last4 TEXT, remit_email TEXT, status TEXT, last_bank_change TEXT);",
       "CREATE TABLE ap_invoices (ap_id TEXT PRIMARY KEY, vendor_id TEXT REFERENCES vendors(vendor_id), vendor_invoice_no TEXT, amount_usd REAL, invoice_date TEXT, due_date TEXT, status TEXT, approver_1 TEXT, approver_2 TEXT, dual_approval_required INTEGER);",
       "CREATE TABLE customer_refunds (refund_id TEXT PRIMARY KEY, account_id TEXT, amount_usd REAL, reason TEXT, status TEXT, requested_by TEXT, approved_by TEXT, requested_at TEXT, ticket TEXT);",
       inserts("vendors", ["vendor_id", "name", "category", "payment_method", "terms", "bank_last4", "remit_email", "status", "last_bank_change"], v_rows),
       inserts("ap_invoices", ["ap_id", "vendor_id", "vendor_invoice_no", "amount_usd", "invoice_date", "due_date", "status", "approver_1", "approver_2", "dual_approval_required"], ap_rows),
       inserts("customer_refunds", ["refund_id", "account_id", "amount_usd", "reason", "status", "requested_by", "approved_by", "requested_at", "ticket"], ref_rows)]
open(f"{ROOT}/db/finance.sql", "w", encoding="utf-8", newline="\n").write("\n".join(fin))

import sqlite3
for f in ("hr", "crm", "analytics", "finance"):
    c = sqlite3.connect(":memory:")
    c.executescript(open(f"{ROOT}/db/{f}.sql", encoding="utf-8").read())
    tabs = [r[0] for r in c.execute("select name from sqlite_master where type='table'")]
    print(f, {t: c.execute(f"select count(*) from {t}").fetchone()[0] for t in tabs})
