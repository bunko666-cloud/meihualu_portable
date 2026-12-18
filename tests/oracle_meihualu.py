#!/usr/bin/env python3
"""Three-way oracle for meihualu: Python reference vs Rust meihualu vs meihualu_portable.
Functional comparison only (no timing).
Usage: oracle_meihualu.py --psql PATH --host SOCKDIR --port PORT --db DB [--rust-schema public|none] --port-schema SCHEMA --outdir DIR --tag NAME
With --rust-schema none only Python vs portable is compared.
The Python reference re-implements the documented meihualu semantics independently, with exact integer
microsecond arithmetic.
Since 0.1.1, +/-infinity timestamps are rejected with SQLSTATE 22008, max_steps / num_buckets above 10000000
with SQLSTATE 54000, and NULL arguments of the non-STRICT functions with SQLSTATE 22004; expected errors are
compared by SQLSTATE and message.
"""
import argparse, subprocess, json, math, os, random, datetime
from decimal import Decimal

ap = argparse.ArgumentParser()
ap.add_argument("--psql", required=True); ap.add_argument("--host", required=True)
ap.add_argument("--port", required=True); ap.add_argument("--db", required=True)
ap.add_argument("--rust-schema", default="none")
ap.add_argument("--port-schema", default="meihualu_portable")
ap.add_argument("--outdir", required=True); ap.add_argument("--tag", required=True)
A = ap.parse_args()

def psql(sql):
    p = subprocess.run([A.psql, "-X", "-q", "-A", "-t", "-h", A.host, "-p", A.port, "-d", A.db, "-v", "ON_ERROR_STOP=0"],
                       input=sql, capture_output=True, text=True)
    return p.stdout, p.stderr

# ---------------- literals ----------------
def q(s): return "'" + s.replace("'", "''") + "'"
def tlit(x): return "NULL" if x is None else q(x)
def nlit(x):
    if x is None: return "NULL"
    return str(x)
def flit(x):
    if x is None: return "NULL"
    if x == "NaN" or (isinstance(x, float) and math.isnan(x)): return "'NaN'::float8"
    f = float(x)
    if math.isinf(f): return "'%sInfinity'::float8" % ("-" if f < 0 else "")
    return repr(f)
def blit(x): return "NULL" if x is None else ("true" if x else "false")
def tsarr(v, prefix=""):
    if v is None: return "NULL::timestamptz[]"
    body = "{" + ",".join("NULL" if x is None else '"%s"' % x for x in v) + "}"
    return q(prefix + body) + "::timestamptz[]"
def txtarr(v):
    if v is None: return "NULL::text[]"
    parts = []
    for x in v:
        if x is None: parts.append("NULL")
        else: parts.append('"' + x.replace("\\", "\\\\").replace('"', '\\"') + '"')
    return q("{" + ",".join(parts) + "}") + "::text[]"
def intarr(v):
    if v is None: return "NULL::int[]"
    return q("{" + ",".join("NULL" if x is None else str(x) for x in v) + "}") + "::int[]"

# ---------------- time conversion (exact) ----------------
def _days_from_civil(y, m, d):
    y -= m <= 2
    era = (y if y >= 0 else y - 399) // 400
    yoe = y - era * 400
    doy = (153 * (m + (-3 if m > 2 else 9)) + 2) // 5 + d - 1
    doe = yoe * 365 + yoe // 4 - yoe // 100 + doy
    return era * 146097 + doe - 719468
EPOCH0 = datetime.datetime(2000, 1, 1, tzinfo=datetime.timezone.utc)
INF = "infinity"; NINF = "-infinity"
def parse_ts(s):
    if s == INF: return math.inf
    if s == NINF: return -math.inf
    bc = s.endswith(" BC")
    if bc: s = s[:-3]
    s2 = s.replace(" ", "T")
    d = datetime.datetime.fromisoformat(s2)
    if bc:
        days = datetime.date(d.year, d.month, d.day).toordinal() - datetime.date(2000, 1, 1).toordinal() - (d.year - 1) - 366 + 1
        # astronomical year numbering: 1 BC = year 0, n BC = year 1-n; no year 0 in the BC label
        y = 1 - d.year
        days = datetime.date(2000, 1, 1).toordinal()  # placeholder replaced below
        import re
        secs = d.hour * 3600 + d.minute * 60 + d.second
        off = d.utcoffset().total_seconds()
        # days from 2000-01-01 to y-m-d (proleptic Gregorian, astronomical year y)
        dd = _days_from_civil(y, d.month, d.day) - _days_from_civil(2000, 1, 1)
        return (dd * 86400 + secs - int(off)) * 1000000 + d.microsecond
    if d.tzinfo is None:  # session TZ Asia/Taipei
        d = d.replace(tzinfo=datetime.timezone(datetime.timedelta(hours=8)))
    delta = d - EPOCH0
    return (delta.days * 86400 + delta.seconds) * 1000000 + delta.microseconds
def us_to_text_utc(u):
    d = EPOCH0 + datetime.timedelta(microseconds=u)
    return d

def secs_us(s):
    # (s * 1e6).round() half away from zero
    d = Decimal(repr(float(s))) * 1000000
    if d >= 0: r = int((d + Decimal("0.5")).to_integral_value(rounding="ROUND_FLOOR"))
    else: r = -int((-d + Decimal("0.5")).to_integral_value(rounding="ROUND_FLOOR"))
    return max(min(r, 2**63 - 1), -2**63)
def finite(x): return not (isinstance(x, float) and (math.isnan(x) or math.isinf(x)))
def bad_nonneg(x): return x is not None and (x < 0 or not finite(x))

ERRK = "ERR"
class E(Exception):
    def __init__(self, msg): self.msg = msg

# ---------------- Python reference ----------------
def prep_ts(ts):
    return [None if x is None else parse_ts(x) for x in ts]

def sorted_events(ts, ev):
    items = []
    for i, (t, e) in enumerate(zip(ts, ev)):
        if t is None or e is None: continue
        items.append((parse_ts(t), i, e))
    s = sorted(items, key=lambda x: x[0])  # python sort stable; inf ordering ok
    return [(a, c) for a, _, c in s]

def funnel_mode(m):
    if m in ("default", ""): return "default"
    if m in ("strict_order", "strict_deduplication", "strict_increase"): return m
    raise E("invalid funnel mode '%s': expected 'default', 'strict_order', 'strict_deduplication', or 'strict_increase'" % m)

def eval_funnel(pairs, n, w, mode):
    if n == 0 or not pairs or w < 0: return 0, []
    bs = [None]*n; bl = [0]*n; bt = [[] for _ in range(n)]
    mr = 0; mrt = []
    for t, s in pairs:
        if s < 0: continue
        if mode == "strict_deduplication" and s > 0 and bs[s] is not None: bs[s] = None
        if mode == "strict_order":
            for k in range(n):
                if bs[k] is not None and k + 1 != s and s != 0: bs[k] = None
        if s == 0:
            bs[0] = t; bl[0] = t; bt[0] = [0]
            if mr == 0: mr = 1; mrt = [0]
        elif bs[s-1] is not None:
            st = bs[s-1]
            within = t >= st and (t - st) <= w
            ok = t > bl[s-1] if mode == "strict_increase" else t >= bl[s-1]
            if within and ok:
                upd = bs[s] is None or st >= bs[s]
                if upd:
                    bs[s] = st; bl[s] = t; bt[s] = bt[s-1] + [t - st]
                    if s + 1 > mr: mr = s + 1; mrt = list(bt[s])
    return mr, mrt

def funnel_pairs(ts, ev, steps):
    sl = [x for x in steps if x is not None]
    pairs = []
    for i, (t, e) in enumerate(zip(ts, ev)):
        if t is None or e is None: continue
        idx = sl.index(e) if e in sl else -1
        if idx >= 0: pairs.append((parse_ts(t), i, idx))
    return sl, [(a, c) for a, _, c in sorted(pairs, key=lambda x: x[0])]

def ref_window_funnel(w, ts, ev, steps, mode, want_times=False):
    m = "default" if want_times else funnel_mode(mode)
    sl, pairs = funnel_pairs(ts, ev, steps)
    if not sl or w < 0 or not finite(w): return (0, []) if want_times else 0
    r, t = eval_funnel(pairs, len(sl), secs_us(w), m)
    return (r, t) if want_times else r

def ref_funnel_counts(m, rs):
    if m <= 0: return []
    c = [0]*m
    for r in rs:
        if r is not None and r > 0:
            for k in range(min(r, m)): c[k] += 1
    return c

def ref_retention(ts, ev, a, r, b, nb):
    if nb <= 0 or b <= 0 or not finite(b): return []
    bu = secs_us(b)
    if bu <= 0: return [False]*nb
    t0 = None; rets = []
    for t, e in zip(ts, ev):
        if t is None or e is None: continue
        u = parse_ts(t)
        if e == a: t0 = u if t0 is None else min(t0, u)
        if e == r: rets.append(u)
    f = [False]*nb
    if t0 is None: return f
    f[0] = True
    for u in rets:
        if u >= t0:
            k = (u - t0) // bu
            if k < nb: f[k] = True
    return f

def sess_vals(ts):
    v = [parse_ts(x) for x in ts if x is not None]
    return sorted(v)

def check_to(t):
    if bad_nonneg(t): raise E("timeout_secs must be non-negative and finite")

def ref_session_ids(ts, to):
    check_to(to); tu = secs_us(to)
    items = [(parse_ts(x), i) for i, x in enumerate(ts) if x is not None]
    out = [None]*len(ts)
    if not items: return out
    items = sorted(items, key=lambda x: x[0])
    sid = 1; prev = items[0][0]; out[items[0][1]] = sid
    for t, i in items[1:]:
        if t - prev > tu: sid += 1
        out[i] = sid; prev = t
    return out

def sessions(v, tu):
    res = []; s = v[0]; e = v[0]; cnt = 1
    for t in v[1:]:
        if t - e > tu:
            res.append((s, e, cnt)); s = t; e = t; cnt = 1
        else:
            e = t; cnt += 1
    res.append((s, e, cnt))
    return res

def ref_session_count(ts, to):
    check_to(to); v = sess_vals(ts)
    if not v: return 0
    return len(sessions(v, secs_us(to)))

def ref_session_durations(ts, to):
    check_to(to); v = sess_vals(ts)
    if not v: return []
    return [(e - s) / 1e6 for s, e, c in sessions(v, secs_us(to))]

def ref_session_bounds(ts, to):
    check_to(to); v = sess_vals(ts)
    if not v: return []
    return [(s, e) for s, e, c in sessions(v, secs_us(to))]

def ref_bounce(ts, to):
    check_to(to); v = sess_vals(ts)
    if not v: return None
    ss = sessions(v, secs_us(to))
    return sum(1 for x in ss if x[2] == 1) / len(ss)

def ref_path_transitions(ts, ev, to, dd):
    if ts is None: raise E("0 was null")
    if ev is None: raise E("1 was null")
    if dd is None: raise E("argument 3 must not be null")
    tu = None
    if to is not None:
        check_to(to); tu = secs_us(to)
    it = sorted_events(ts, ev)
    if len(it) < 2: return []
    edges = []; pt, pe = it[0]
    for t, e in it[1:]:
        if tu is not None and (t - pt) > tu:
            pt, pe = t, e; continue
        if dd and e == pe:
            pt = t; continue
        edges.append(pe + " -> " + e); pt, pe = t, e
    return edges

def ref_path_compact(ts, ev, ml, dd):
    if ml <= 0: return ""
    it = sorted_events(ts, ev)
    if not it: return ""
    out = []; prev = None
    for _, e in it:
        if dd and prev is not None and prev == e: continue
        out.append(e); prev = e
        if len(out) >= ml: break
    return " -> ".join(out)

def ref_sequence_match(ts, ev, pat, gap):
    if ts is None: raise E("0 was null")
    if ev is None: raise E("1 was null")
    if pat is None: raise E("2 was null")
    p = [x for x in pat if x is not None]
    if not p: return True
    gu = None
    if gap is not None:
        if bad_nonneg(gap): raise E("max_gap_secs must be non-negative and finite")
        gu = secs_us(gap)
    it = sorted_events(ts, ev)
    if not it: return False
    m = len(p); st = [None]*m
    for t, e in it:
        for k in reversed(range(m)):
            if p[k] == e:
                if k == 0:
                    st[0] = t
                    if m == 1: return True
                elif st[k-1] is not None:
                    if gu is None or (t - st[k-1]) <= gu:
                        st[k] = t
                        if k + 1 == m: return True
    return False

def ref_tbe(ts, ev, f, t2, mode):
    if mode not in ("first", "min", "median"): raise E("invalid mode '%s': expected 'first', 'min', or 'median'" % mode)
    it = sorted_events(ts, ev)
    if not it: return None
    deltas = []; pend = None
    for t, e in it:
        if e == t2 and pend is not None:
            d = t - pend
            if mode == "first": return d / 1e6
            deltas.append(d); pend = None
        if e == f and pend is None: pend = t
    if not deltas: return None
    if mode == "min": return min(deltas) / 1e6
    ds = sorted(deltas); n = len(ds)
    med = float(ds[n//2]) if n % 2 == 1 else (float(ds[n//2-1]) + float(ds[n//2])) / 2.0
    return med / 1e6

# ---------------- datasets ----------------
rng = random.Random(20261218)
def fmt(sec, base="2026-03-01 00:00:00"):
    d = datetime.datetime.fromisoformat(base) + datetime.timedelta(seconds=sec)
    return d.isoformat(sep=" ") + "+08"

DS = []  # (name, ts, events)
def add(name, ts, ev): DS.append((name, ts, ev))
EV = ["view", "cart", "checkout", "pay", "other"]
for k in range(12):
    n = rng.randint(3, 25)
    t = sorted(rng.randint(0, 7200) for _ in range(n))
    add("rand%02d" % k, [fmt(x) for x in t], [rng.choice(EV) for _ in range(n)])
for k in range(6):
    n = rng.randint(4, 20)
    t = [rng.randint(0, 3600) for _ in range(n)]  # unsorted
    add("unsorted%02d" % k, [fmt(x) for x in t], [rng.choice(EV[:4]) for _ in range(n)])
for k in range(4):
    n = rng.randint(5, 18)
    t = sorted(rng.choice([0, 60, 120, 600, 1800]) for _ in range(n))  # ties
    add("ties%02d" % k, [fmt(x) for x in t], [rng.choice(EV[:4]) for _ in range(n)])
add("basic", [fmt(0), fmt(60), fmt(120), fmt(300), fmt(4000)], ["view", "cart", "checkout", "pay", "view"])
add("empty", [], [])
add("single", [fmt(0)], ["view"])
add("null_ts", [fmt(0), None, fmt(120), fmt(200)], ["view", "cart", "checkout", "pay"])
add("null_ev", [fmt(0), fmt(60), fmt(120), fmt(200)], ["view", None, "checkout", "pay"])
add("all_null", [None, None], [None, None])
add("repeats", [fmt(i * 30) for i in range(10)], ["view", "view", "cart", "cart", "cart", "checkout", "view", "pay", "pay", "view"])
add("strict_order_case", [fmt(0), fmt(10), fmt(20), fmt(30), fmt(40), fmt(50)], ["view", "checkout", "cart", "view", "cart", "checkout"])
add("dedup_case", [fmt(0), fmt(10), fmt(20), fmt(30), fmt(40)], ["view", "cart", "cart", "checkout", "cart"])
add("micro", ["2026-03-01 00:00:00.000001+08", "2026-03-01 00:00:00.000002+08", "2026-03-01 00:00:00.000004+08"], ["view", "cart", "checkout"])
add("utc_offset", ["2026-02-28 16:00:00+00", "2026-03-01 00:30:00+08", "2026-03-01 01:00:00+09"], ["view", "cart", "checkout"])
add("no_tz", ["2026-03-01 00:00:00", "2026-03-01 00:10:00", "2026-03-01 00:20:00"], ["view", "cart", "checkout"])
add("special_names", [fmt(0), fmt(10), fmt(20), fmt(30)], ["a,b", '"q"', "x y", "a,b"])
add("unicode", [fmt(0), fmt(10), fmt(20)], ["瀏覽", "加入購物車", "結帳"])
add("unequal_len", [fmt(0), fmt(10), fmt(20), fmt(30)], ["view", "cart"])
add("unequal_len2", [fmt(0), fmt(10)], ["view", "cart", "checkout"])
add("sessions_gap", [fmt(0), fmt(60), fmt(120), fmt(4000), fmt(4060), fmt(20000), fmt(30000)], ["view", "cart", "view", "checkout", "pay", "view", "cart"])
add("far_future", ["2500-01-01 00:00:00+08", "2500-01-01 00:00:30+08", "2500-01-02 00:00:00+08"], ["view", "cart", "checkout"])
add("bc", ["0044-03-15 00:00:00+08 BC", "0044-03-15 00:10:00+08 BC", "0044-03-16 00:00:00+08 BC"], ["view", "cart", "checkout"])
INFDS = [
  ("inf_pos", [fmt(0), "infinity", fmt(60)], ["view", "cart", "checkout"]),
  ("inf_neg", ["-infinity", fmt(0), fmt(60)], ["view", "cart", "checkout"]),
  ("inf_both", ["-infinity", fmt(0), "infinity"], ["view", "cart", "checkout"]),
  ("inf_only", ["-infinity", "infinity"], ["view", "cart"]),
  ("inf_dup", ["infinity", "infinity", fmt(0)], ["view", "cart", "checkout"]),
]

STEPS = [["view", "cart", "checkout"], ["view", "cart", "checkout", "pay"], ["cart", "view"], ["view"], ["view", "view"]]
MODES = ["default", "strict_order", "strict_deduplication", "strict_increase", ""]
WINS = [0, 60, 600, 3600, 86400]

cases = []  # dict(fn, key, sql(schema), expected or ('ERR', msg), kind)
def C(fn, key, sql, exp, kind):
    cases.append(dict(fn=fn, key=key, sql=sql, exp=exp, kind=kind))
def tryref(f, *a):
    try: return f(*a)
    except E as e: return (ERRK, e.msg)

for name, ts, ev in DS + INFDS:
    for si, steps in enumerate(STEPS):
        for mode in MODES:
            w = WINS[(si + len(mode)) % len(WINS)]
            C("meihualu_window_funnel", "%s/s%d/%s" % (name, si, mode or "empty"),
              lambda S, w=w, ts=ts, ev=ev, steps=steps, mode=mode: "%s.meihualu_window_funnel(%s, %s, %s, %s, %s)" % (S, flit(w), tsarr(ts), txtarr(ev), txtarr(steps), q(mode)),
              tryref(ref_window_funnel, w, ts, ev, steps, mode), "int")
    for w in [60, 3600]:
        C("meihualu_funnel_step_times", "%s/w%d" % (name, w),
          lambda S, w=w, ts=ts, ev=ev: "%s.meihualu_funnel_step_times(%s, %s, %s, %s)" % (S, flit(w), tsarr(ts), txtarr(ev), txtarr(STEPS[1])),
          tryref(ref_window_funnel, w, ts, ev, STEPS[1], "default", True)[1], "fusec")
    # i32 version
    imap = {e: i + 1 for i, e in enumerate(EV)}
    iev = [None if e is None else imap.get(e, 9) for e in ev]
    for mode in ["default", "strict_order"]:
        C("meihualu_window_funnel_i32", "%s/%s" % (name, mode),
          lambda S, ts=ts, iev=iev, mode=mode: "%s.meihualu_window_funnel_i32(600, %s, %s, %s, %s)" % (S, tsarr(ts), intarr(iev), intarr([1, 2, 3]), q(mode)),
          tryref(ref_window_funnel, 600, ts, iev, [1, 2, 3], mode), "int")
    for a, r, b, nb in [("view", "view", 3600, 3), ("view", "cart", 60, 5), ("cart", "pay", 86400, 2), ("pay", "view", 0.5, 4)]:
        C("meihualu_retention", "%s/%s/%s" % (name, a, r),
          lambda S, ts=ts, ev=ev, a=a, r=r, b=b, nb=nb: "%s.meihualu_retention(%s, %s, %s, %s, %s, %d)" % (S, tsarr(ts), txtarr(ev), q(a), q(r), flit(b), nb),
          ref_retention(ts, ev, a, r, b, nb), "bool")
    for to in [30, 600, 3600]:
        C("meihualu_session_ids", "%s/%d" % (name, to),
          lambda S, ts=ts, to=to: "%s.meihualu_session_ids(%s, %s)" % (S, tsarr(ts), flit(to)), ref_session_ids(ts, to), "intarr_null")
        C("meihualu_session_count", "%s/%d" % (name, to),
          lambda S, ts=ts, to=to: "%s.meihualu_session_count(%s, %s)" % (S, tsarr(ts), flit(to)), ref_session_count(ts, to), "int")
        C("meihualu_session_durations", "%s/%d" % (name, to),
          lambda S, ts=ts, to=to: "%s.meihualu_session_durations(%s, %s)" % (S, tsarr(ts), flit(to)), ref_session_durations(ts, to), "floatarr")
        C("meihualu_session_bounds", "%s/%d" % (name, to),
          lambda S, ts=ts, to=to: "%s.meihualu_session_bounds(%s, %s)" % (S, tsarr(ts), flit(to)), ref_session_bounds(ts, to), "bounds")
        C("meihualu_session_bounce_rate", "%s/%d" % (name, to),
          lambda S, ts=ts, to=to: "%s.meihualu_session_bounce_rate(%s, %s)" % (S, tsarr(ts), flit(to)), ref_bounce(ts, to), "float")
    for to, dd in [(None, True), (None, False), (600, True), (60, False)]:
        C("meihualu_path_transitions", "%s/%s/%s" % (name, to, dd),
          lambda S, ts=ts, ev=ev, to=to, dd=dd: "%s.meihualu_path_transitions(%s, %s, %s, %s)" % (S, tsarr(ts), txtarr(ev), flit(to), blit(dd)),
          tryref(ref_path_transitions, ts, ev, to, dd), "textarr")
    for ml, dd in [(10, True), (2, True), (10, False), (0, True)]:
        C("meihualu_path_compact", "%s/%d/%s" % (name, ml, dd),
          lambda S, ts=ts, ev=ev, ml=ml, dd=dd: "%s.meihualu_path_compact(%s, %s, %d, %s)" % (S, tsarr(ts), txtarr(ev), ml, blit(dd)),
          ref_path_compact(ts, ev, ml, dd), "text")
    for pat, gap in [(["view", "cart"], None), (["view", "checkout", "pay"], None), (["view", "cart"], 60), (["cart", "view"], 3600), ([], None), (["pay"], 0)]:
        C("meihualu_sequence_match", "%s/%s/%s" % (name, ">".join(pat), gap),
          lambda S, ts=ts, ev=ev, pat=pat, gap=gap: "%s.meihualu_sequence_match(%s, %s, %s, %s)" % (S, tsarr(ts), txtarr(ev), txtarr(pat), flit(gap)),
          tryref(ref_sequence_match, ts, ev, pat, gap), "bool1")
    for f, t2, mode in [("view", "cart", "first"), ("view", "pay", "min"), ("view", "cart", "median"), ("cart", "view", "median"), ("pay", "pay", "min")]:
        C("meihualu_time_between_events", "%s/%s/%s/%s" % (name, f, t2, mode),
          lambda S, ts=ts, ev=ev, f=f, t2=t2, mode=mode: "%s.meihualu_time_between_events(%s, %s, %s, %s, %s)" % (S, tsarr(ts), txtarr(ev), q(f), q(t2), q(mode)),
          tryref(ref_tbe, ts, ev, f, t2, mode), "float")

# funnel_counts
FC = [(3, [0, 1, 2, 3, 4]), (0, [1]), (-1, [1]), (5, []), (4, [None, 2, -3]), (1, [1, 1, 1]), (6, [6, 7, None]), (3, [None, None])]
for i in range(12):
    FC.append((rng.randint(1, 8), [rng.choice([None, -1, 0, 1, 2, 3, 5, 9]) for _ in range(rng.randint(0, 15))]))
for m, rs in FC:
    C("meihualu_funnel_counts", "%d/%s" % (m, rs), lambda S, m=m, rs=rs: "%s.meihualu_funnel_counts(%d, %s)" % (S, m, intarr(rs)), ref_funnel_counts(m, rs), "intarr")

# edge parameters: invalid modes, negative/NaN/inf params, NULL arguments, NULL arrays, multidimensional, lower bounds
b = DS[6]
bts, bev = b[1], b[2]
def E_(msg): return (ERRK, msg)
edge = []
for mode in ["DEFAULT", "strict", "strict order", "x"]:
    edge.append(("meihualu_window_funnel", "badmode/" + mode, lambda S, mode=mode: "%s.meihualu_window_funnel(600, %s, %s, ARRAY['view','cart'], %s)" % (S, tsarr(bts), txtarr(bev), q(mode)), E_("invalid funnel mode '%s': expected 'default', 'strict_order', 'strict_deduplication', or 'strict_increase'" % mode), "int"))
    edge.append(("meihualu_window_funnel_i32", "badmode/" + mode, lambda S, mode=mode: "%s.meihualu_window_funnel_i32(600, %s, ARRAY[1,2], ARRAY[1,2], %s)" % (S, tsarr(bts), q(mode)), E_("invalid funnel mode '%s': expected 'default', 'strict_order', 'strict_deduplication', or 'strict_increase'" % mode), "int"))
for w in [-1, "NaN", "Infinity", "-Infinity", 0.0000005, 0.0000015]:
    edge.append(("meihualu_window_funnel", "win/%s" % w, lambda S, w=w: "%s.meihualu_window_funnel(%s, %s, %s, ARRAY['view','cart'])" % (S, flit(w) if isinstance(w, str) else flit(w), tsarr(["2026-03-01 00:00:00+08", "2026-03-01 00:00:00.000001+08"]), txtarr(["view", "cart"])),
                 ref_window_funnel(float(w), ["2026-03-01 00:00:00+08", "2026-03-01 00:00:00.000001+08"], ["view", "cart"], ["view", "cart"], "default"), "int"))
    edge.append(("meihualu_funnel_step_times", "win/%s" % w, lambda S, w=w: "%s.meihualu_funnel_step_times(%s, %s, %s, ARRAY['view','cart'])" % (S, flit(w), tsarr(["2026-03-01 00:00:00+08", "2026-03-01 00:00:00.000001+08"]), txtarr(["view", "cart"])),
                 ref_window_funnel(float(w), ["2026-03-01 00:00:00+08", "2026-03-01 00:00:00.000001+08"], ["view", "cart"], ["view", "cart"], "default", True)[1], "fusec"))
edge.append(("meihualu_window_funnel", "empty_steps", lambda S: "%s.meihualu_window_funnel(600, %s, %s, '{}'::text[])" % (S, tsarr(bts), txtarr(bev)), 0, "int"))
edge.append(("meihualu_window_funnel", "null_steps", lambda S: "%s.meihualu_window_funnel(600, %s, %s, ARRAY['view',NULL,'cart'])" % (S, tsarr(bts), txtarr(bev)), ref_window_funnel(600, bts, bev, ["view", None, "cart"], "default"), "int"))
edge.append(("meihualu_window_funnel", "lower_bound0", lambda S: "%s.meihualu_window_funnel(600, '[0:2]={%s}'::timestamptz[], '{%s}'::text[], ARRAY['view','cart','checkout'])" % (S, ",".join('"%s"' % x for x in bts[:3]), ",".join(bev[:3])), ref_window_funnel(600, bts[:3], bev[:3], ["view", "cart", "checkout"], "default"), "int"))
for bsec in [0, -5, "NaN", "Infinity", 1e-7]:
    edge.append(("meihualu_retention", "bucket/%s" % bsec, lambda S, bsec=bsec: "%s.meihualu_retention(%s, %s, 'view', 'cart', %s, 3)" % (S, tsarr(bts), txtarr(bev), flit(bsec)), ref_retention(bts, bev, "view", "cart", float(bsec), 3), "bool"))
edge.append(("meihualu_retention", "nb0", lambda S: "%s.meihualu_retention(%s, %s, 'view', 'cart', 60, 0)" % (S, tsarr(bts), txtarr(bev)), [], "bool"))
edge.append(("meihualu_retention", "nbneg", lambda S: "%s.meihualu_retention(%s, %s, 'view', 'cart', 60, -2)" % (S, tsarr(bts), txtarr(bev)), [], "bool"))
for fn, kind in [("meihualu_session_ids", "intarr_null"), ("meihualu_session_count", "int"), ("meihualu_session_durations", "floatarr"), ("meihualu_session_bounds", "bounds"), ("meihualu_session_bounce_rate", "float")]:
    for to in [-1, "NaN", "Infinity", "-Infinity"]:
        edge.append((fn, "badtimeout/%s" % to, lambda S, fn=fn, to=to: "%s.%s(%s, %s)" % (S, fn, tsarr(bts), flit(to)), E_("timeout_secs must be non-negative and finite"), kind))
    edge.append((fn, "null_timeout", lambda S, fn=fn: "%s.%s(%s, NULL)" % (S, fn, tsarr(bts)), None, kind))
    edge.append((fn, "null_ts_arg", lambda S, fn=fn: "%s.%s(NULL, 60)" % (S, fn), None, kind))
    edge.append((fn, "all_null_elems", lambda S, fn=fn: "%s.%s(ARRAY[NULL,NULL]::timestamptz[], 60)" % (S, fn), {"meihualu_session_ids": [None, None], "meihualu_session_count": 0, "meihualu_session_durations": [], "meihualu_session_bounds": [], "meihualu_session_bounce_rate": None}[fn], kind))
edge.append(("meihualu_session_ids", "multidim", lambda S: "%s.meihualu_session_ids(ARRAY[[%s, %s],[%s, %s]]::timestamptz[], 60)" % (S, *[q(fmt(x)) for x in (0, 30, 5000, 5010)]), ref_session_ids([fmt(x) for x in (0, 30, 5000, 5010)], 60), "intarr_null"))
edge.append(("meihualu_session_ids", "lower_bound0", lambda S: "%s.meihualu_session_ids('[0:2]={%s}'::timestamptz[], 60)" % (S, ",".join('"%s"' % fmt(x) for x in (0, 30, 5000))), ref_session_ids([fmt(x) for x in (0, 30, 5000)], 60), "intarr_null"))
# NULL arguments of strict functions -> NULL
for fn, call, kind in [
    ("meihualu_window_funnel", "meihualu_window_funnel(NULL, %s, %s, ARRAY['view'])" % (tsarr(bts), txtarr(bev)), "int"),
    ("meihualu_window_funnel", "meihualu_window_funnel(60, NULL, %s, ARRAY['view'])" % txtarr(bev), "int"),
    ("meihualu_window_funnel", "meihualu_window_funnel(60, %s, NULL, ARRAY['view'])" % tsarr(bts), "int"),
    ("meihualu_window_funnel", "meihualu_window_funnel(60, %s, %s, NULL)" % (tsarr(bts), txtarr(bev)), "int"),
    ("meihualu_window_funnel", "meihualu_window_funnel(60, %s, %s, ARRAY['view'], NULL)" % (tsarr(bts), txtarr(bev)), "int"),
    ("meihualu_window_funnel_i32", "meihualu_window_funnel_i32(60, %s, NULL, ARRAY[1])" % tsarr(bts), "int"),
    ("meihualu_funnel_step_times", "meihualu_funnel_step_times(60, NULL, %s, ARRAY['view'])" % txtarr(bev), "fusec"),
    ("meihualu_funnel_counts", "meihualu_funnel_counts(NULL, ARRAY[1])", "intarr"),
    ("meihualu_funnel_counts", "meihualu_funnel_counts(3, NULL)", "intarr"),
    ("meihualu_retention", "meihualu_retention(%s, %s, NULL, 'cart', 60, 3)" % (tsarr(bts), txtarr(bev)), "bool"),
    ("meihualu_path_compact", "meihualu_path_compact(NULL, %s)" % txtarr(bev), "text"),
    ("meihualu_path_compact", "meihualu_path_compact(%s, %s, NULL)" % (tsarr(bts), txtarr(bev)), "text"),
    ("meihualu_path_compact", "meihualu_path_compact(%s, %s, 3, NULL)" % (tsarr(bts), txtarr(bev)), "text"),
    ("meihualu_time_between_events", "meihualu_time_between_events(%s, %s, NULL, 'cart')" % (tsarr(bts), txtarr(bev)), "float"),
    ("meihualu_time_between_events", "meihualu_time_between_events(%s, %s, 'view', 'cart', NULL)" % (tsarr(bts), txtarr(bev)), "float"),
]:
    edge.append((fn, "null_arg/" + call[:60], lambda S, call=call: S + "." + call, None, kind))
# non-strict functions with NULL arrays
edge.append(("meihualu_path_transitions", "null_ts", lambda S: "%s.meihualu_path_transitions(NULL, %s)" % (S, txtarr(bev)), E_("0 was null"), "textarr"))
edge.append(("meihualu_path_transitions", "null_events", lambda S: "%s.meihualu_path_transitions(%s, NULL)" % (S, tsarr(bts)), E_("1 was null"), "textarr"))
edge.append(("meihualu_path_transitions", "null_dedup", lambda S: "%s.meihualu_path_transitions(%s, %s, NULL, NULL)" % (S, tsarr(bts), txtarr(bev)), E_("argument 3 must not be null"), "textarr"))
edge.append(("meihualu_path_transitions", "all_null", lambda S: "%s.meihualu_path_transitions(NULL, NULL, NULL, NULL)" % S, E_("0 was null"), "textarr"))
for to in [-1, "NaN", "Infinity"]:
    edge.append(("meihualu_path_transitions", "badtimeout/%s" % to, lambda S, to=to: "%s.meihualu_path_transitions(%s, %s, %s)" % (S, tsarr(bts), txtarr(bev), flit(to)), E_("timeout_secs must be non-negative and finite"), "textarr"))
edge.append(("meihualu_sequence_match", "null_ts", lambda S: "%s.meihualu_sequence_match(NULL, %s, ARRAY['view'])" % (S, txtarr(bev)), E_("0 was null"), "bool1"))
edge.append(("meihualu_sequence_match", "null_events", lambda S: "%s.meihualu_sequence_match(%s, NULL, ARRAY['view'])" % (S, tsarr(bts)), E_("1 was null"), "bool1"))
edge.append(("meihualu_sequence_match", "null_pattern", lambda S: "%s.meihualu_sequence_match(%s, %s, NULL)" % (S, tsarr(bts), txtarr(bev)), E_("2 was null"), "bool1"))
edge.append(("meihualu_sequence_match", "null_ts_empty_pattern", lambda S: "%s.meihualu_sequence_match(NULL, NULL, '{}'::text[])" % S, E_("0 was null"), "bool1"))
edge.append(("meihualu_sequence_match", "null_gap", lambda S: "%s.meihualu_sequence_match(%s, %s, ARRAY['view','cart'], NULL)" % (S, tsarr(bts), txtarr(bev)), ref_sequence_match(bts, bev, ["view", "cart"], None), "bool1"))
edge.append(("meihualu_sequence_match", "pattern_null_elem", lambda S: "%s.meihualu_sequence_match(%s, %s, ARRAY['view',NULL,'cart'])" % (S, tsarr(bts), txtarr(bev)), ref_sequence_match(bts, bev, ["view", None, "cart"], None), "bool1"))
for g in [-1, "NaN", "Infinity"]:
    edge.append(("meihualu_sequence_match", "badgap/%s" % g, lambda S, g=g: "%s.meihualu_sequence_match(%s, %s, ARRAY['view','cart'], %s)" % (S, tsarr(bts), txtarr(bev), flit(g)), E_("max_gap_secs must be non-negative and finite"), "bool1"))
for mode in ["x", "FIRST", ""]:
    edge.append(("meihualu_time_between_events", "badmode/" + mode, lambda S, mode=mode: "%s.meihualu_time_between_events(%s, %s, 'view', 'cart', %s)" % (S, tsarr(bts), txtarr(bev), q(mode)), E_("invalid mode '%s': expected 'first', 'min', or 'median'" % mode), "float"))
for e in edge: C(*e)

# ---------------- 0.1.1 cases ----------------
def NULLARG(fn, param): return (ERRK, '%s: argument "%s" must not be NULL' % (fn, param), "22004")
def INFERR(fn): return (ERRK, '%s: infinite timestamp is not supported (argument "ts")' % fn, "22008")
INFMSG_HINT = "Remove 'infinity' or '-infinity' from the timestamp array."

# updated expectations for the NULL-argument cases of the non-STRICT functions
NULLMAP = {
  ("meihualu_path_transitions", "null_ts"): NULLARG("meihualu_path_transitions", "ts"),
  ("meihualu_path_transitions", "null_events"): NULLARG("meihualu_path_transitions", "events"),
  ("meihualu_path_transitions", "null_dedup"): NULLARG("meihualu_path_transitions", "dedup_consecutive"),
  ("meihualu_path_transitions", "all_null"): NULLARG("meihualu_path_transitions", "ts"),
  ("meihualu_sequence_match", "null_ts"): NULLARG("meihualu_sequence_match", "ts"),
  ("meihualu_sequence_match", "null_events"): NULLARG("meihualu_sequence_match", "events"),
  ("meihualu_sequence_match", "null_pattern"): NULLARG("meihualu_sequence_match", "pattern"),
  ("meihualu_sequence_match", "null_ts_empty_pattern"): NULLARG("meihualu_sequence_match", "ts"),
}
for c in cases:
    k = (c["fn"], c["key"])
    if k in NULLMAP: c["exp"] = NULLMAP[k]

# every infinity dataset now expects 22008 in all 13 functions that take timestamptz[]
n_inf_upd = 0
for c in cases:
    if c["key"].startswith("inf_") and not c["key"].startswith("inf011"):
        c["exp"] = INFERR(c["fn"]); n_inf_upd += 1

IT = "ARRAY['%s','infinity']::timestamptz[]" % fmt(0)
NT = "ARRAY['-infinity','%s']::timestamptz[]" % fmt(60)
EV2 = "ARRAY['view','cart']"
def inf_calls(T):
    return [
      ("meihualu_window_funnel", "int", "%s.meihualu_window_funnel(600, %s, %s, ARRAY['view','cart'])"),
      ("meihualu_window_funnel_i32", "int", "%s.meihualu_window_funnel_i32(600, %s, ARRAY[1,2], ARRAY[1,2])"),
      ("meihualu_funnel_step_times", "fusec", "%s.meihualu_funnel_step_times(600, %s, %s, ARRAY['view','cart'])"),
      ("meihualu_retention", "bool", "%s.meihualu_retention(%s, %s, 'view', 'cart', 60, 3)"),
      ("meihualu_session_ids", "intarr_null", "%s.meihualu_session_ids(%s, 60)"),
      ("meihualu_session_count", "int", "%s.meihualu_session_count(%s, 60)"),
      ("meihualu_session_durations", "floatarr", "%s.meihualu_session_durations(%s, 60)"),
      ("meihualu_session_bounds", "bounds", "%s.meihualu_session_bounds(%s, 60)"),
      ("meihualu_session_bounce_rate", "float", "%s.meihualu_session_bounce_rate(%s, 60)"),
      ("meihualu_path_transitions", "textarr", "%s.meihualu_path_transitions(%s, %s)"),
      ("meihualu_path_compact", "text", "%s.meihualu_path_compact(%s, %s)"),
      ("meihualu_sequence_match", "bool1", "%s.meihualu_sequence_match(%s, %s, ARRAY['view','cart'])"),
      ("meihualu_time_between_events", "float", "%s.meihualu_time_between_events(%s, %s, 'view', 'cart')"),
    ]
for tag, T in [("inf011_pos", IT), ("inf011_neg", NT), ("inf011_multidim", "ARRAY[['-infinity','%s'],['%s','%s']]::timestamptz[]" % (fmt(0), fmt(10), fmt(20))),
               ("inf011_with_null_elem", "ARRAY[NULL,'infinity']::timestamptz[]")]:
    for fn, kind, tmpl in inf_calls(T):
        C(fn, tag, lambda S, tmpl=tmpl, T=T: tmpl % ((S, T, EV2) if tmpl.count("%s") == 3 else (S, T)), INFERR(fn), kind)

# infinity combined with other invalid arguments: the infinity check runs first in every function
C("meihualu_window_funnel", "inf011_badmode", lambda S: "%s.meihualu_window_funnel(600, %s, %s, ARRAY['view'], 'nope')" % (S, IT, EV2), INFERR("meihualu_window_funnel"), "int")
C("meihualu_session_count", "inf011_badtimeout", lambda S: "%s.meihualu_session_count(%s, -1)" % (S, IT), INFERR("meihualu_session_count"), "int")
C("meihualu_time_between_events", "inf011_badmode", lambda S: "%s.meihualu_time_between_events(%s, %s, 'view', 'cart', 'x')" % (S, IT, EV2), INFERR("meihualu_time_between_events"), "float")
C("meihualu_path_transitions", "inf011_badtimeout", lambda S: "%s.meihualu_path_transitions(%s, %s, -5)" % (S, IT, EV2), INFERR("meihualu_path_transitions"), "textarr")
C("meihualu_sequence_match", "inf011_badgap", lambda S: "%s.meihualu_sequence_match(%s, %s, ARRAY['view'], -5)" % (S, IT, EV2), INFERR("meihualu_sequence_match"), "bool1")
# NULL before infinity (non-STRICT functions): NULL argument error first
C("meihualu_path_transitions", "null011_events_and_inf_ts", lambda S: "%s.meihualu_path_transitions(%s, NULL)" % (S, IT), NULLARG("meihualu_path_transitions", "events"), "textarr")
C("meihualu_path_transitions", "null011_dedup_and_inf_ts", lambda S: "%s.meihualu_path_transitions(%s, %s, NULL, NULL)" % (S, IT, EV2), NULLARG("meihualu_path_transitions", "dedup_consecutive"), "textarr")
C("meihualu_path_transitions", "null011_ts_null_events_null", lambda S: "%s.meihualu_path_transitions(NULL, NULL)" % S, NULLARG("meihualu_path_transitions", "ts"), "textarr")
C("meihualu_sequence_match", "null011_events_and_inf_ts", lambda S: "%s.meihualu_sequence_match(%s, NULL, ARRAY['view'])" % (S, IT), NULLARG("meihualu_sequence_match", "events"), "bool1")
C("meihualu_sequence_match", "null011_pattern_and_inf_ts", lambda S: "%s.meihualu_sequence_match(%s, %s, NULL)" % (S, IT, EV2), NULLARG("meihualu_sequence_match", "pattern"), "bool1")
C("meihualu_sequence_match", "null011_all_null", lambda S: "%s.meihualu_sequence_match(NULL, NULL, NULL)" % S, NULLARG("meihualu_sequence_match", "ts"), "bool1")
C("meihualu_path_transitions", "null011_events_null_ts_ok", lambda S: "%s.meihualu_path_transitions(%s, NULL, 60, false)" % (S, tsarr(bts)), NULLARG("meihualu_path_transitions", "events"), "textarr")
# STRICT functions: NULL ts argument with infinity elsewhere -> NULL
C("meihualu_window_funnel", "null011_ts_arg", lambda S: "%s.meihualu_window_funnel(600, NULL, %s, ARRAY['view'])" % (S, EV2), None, "int")
C("meihualu_retention", "null011_ts_arg", lambda S: "%s.meihualu_retention(NULL, %s, 'view', 'cart', 60, 3)" % (S, EV2), None, "bool")
C("meihualu_session_bounds", "null011_ts_arg", lambda S: "%s.meihualu_session_bounds(NULL, 60)" % S, None, "bounds")

# funnel_counts / retention limits
def LIMFC(m): return (ERRK, "meihualu_funnel_counts: max_steps %d is too large (limit 10000000)" % m, "54000")
def LIMRT(n): return (ERRK, "meihualu_retention: num_buckets %d is too large (limit 10000000)" % n, "54000")
for m in [10000001, 20000000, 1073741823, 2147483647]:
    C("meihualu_funnel_counts", "limit011/%d" % m, lambda S, m=m: "%s.meihualu_funnel_counts(%d, ARRAY[1,3])" % (S, m), LIMFC(m), "intarr")
C("meihualu_funnel_counts", "limit011/10000000", lambda S: "array_length(%s.meihualu_funnel_counts(10000000, ARRAY[1,3]), 1)" % S, 10000000, "int")
C("meihualu_funnel_counts", "limit011/9999999", lambda S: "array_length(%s.meihualu_funnel_counts(9999999, ARRAY[1,3]), 1)" % S, 9999999, "int")
for n in [10000001, 50000000, 1073741823, 2147483647]:
    C("meihualu_retention", "limit011/%d" % n, lambda S, n=n: "%s.meihualu_retention(%s, %s, 'view', 'cart', 60, %d)" % (S, tsarr(bts), txtarr(bev), n), LIMRT(n), "bool")
C("meihualu_retention", "limit011/10000000", lambda S: "array_length(%s.meihualu_retention(%s, %s, 'view', 'cart', 60, 10000000), 1)" % (S, tsarr(bts), txtarr(bev)), 10000000, "int")
C("meihualu_retention", "limit011/inf_ts_and_big_nb", lambda S: "%s.meihualu_retention(%s, %s, 'view', 'cart', 60, 20000000)" % (S, IT, EV2), INFERR("meihualu_retention"), "bool")

# ---------------- execution ----------------
def run(schema):
    lines = ["SET statement_timeout = '120s';", "SET temp_file_limit = '1GB';", "SET timezone = 'Asia/Taipei';",
             "CREATE TEMP TABLE _oc(i int, v text);", "CREATE TEMP TABLE _oe(i int, s text, m text);"]
    for i, c in enumerate(cases):
        expr = c["sql"](schema)
        lines.append("DO $o$ DECLARE r text; BEGIN r := (%s)::text; INSERT INTO _oc VALUES (%d, r); EXCEPTION WHEN OTHERS THEN INSERT INTO _oe VALUES (%d, SQLSTATE, SQLERRM); END $o$;" % (expr, i, i))
    lines.append("SELECT json_build_object('ok', (SELECT coalesce(json_agg(json_build_array(i, v) ORDER BY i), '[]') FROM _oc), 'err', (SELECT coalesce(json_agg(json_build_array(i, s, m) ORDER BY i), '[]') FROM _oe));")
    out, err = psql("\n".join(lines))
    res = {}
    js = None
    for line in out.splitlines():
        line = line.strip()
        if line.startswith("{"): js = json.loads(line)
    if js is None:
        raise SystemExit("no result from %s: %s %s" % (schema, out[-2000:], err[-2000:]))
    for i, v in js["ok"]: res[i] = ("OK", v)
    for i, s, m in js["err"]: res[i] = ("ERR", s, m)
    return res, err

# ---------------- comparison ----------------
def parse_pg_array_text(s):
    # parse 1-d array literal into list of strings/None (handles quoting)
    if s is None: return None
    if s.startswith("["):  # dimension prefix
        s = s[s.index("=") + 1:]
    inner = s[1:-1]
    out = []; i = 0; n = len(inner)
    if inner == "": return out
    while i < n:
        if inner[i] == '"':
            j = i + 1; buf = ""
            while True:
                ch = inner[j]
                if ch == "\\": buf += inner[j+1]; j += 2; continue
                if ch == '"': break
                buf += ch; j += 1
            out.append(buf); i = j + 1
            if i < n and inner[i] == ",": i += 1
        else:
            j = inner.find(",", i)
            if j < 0: j = n
            tok = inner[i:j]
            out.append(None if tok == "NULL" else tok)
            i = j + 1
    return out

def feq(a, b):
    if a is None or b is None: return a is None and b is None
    return abs(a - b) <= 1e-9 * max(1.0, abs(a), abs(b))

def parse_bound(t):
    t = t.strip()
    if t.startswith('"') and t.endswith('"'):
        t = t[1:-1].replace('\\"', '"')
    if t in ("infinity", "-infinity"): return math.inf if t == "infinity" else -math.inf
    return parse_ts(t)

def parse_ranges(s):
    # tstzrange[] literal: {"[a,b]","[c,d]"}
    elems = parse_pg_array_text(s)
    res = []
    for e in elems:
        if e == "empty": res.append("empty"); continue
        assert e[0] == "[" and e[-1] == "]", e
        body = e[1:-1]
        # split on comma not inside quotes
        parts = []; buf = ""; inq = False; k = 0
        while k < len(body):
            ch = body[k]
            if ch == "\\" and inq: buf += body[k:k+2]; k += 2; continue
            if ch == '"': inq = not inq
            if ch == "," and not inq: parts.append(buf); buf = ""
            else: buf += ch
            k += 1
        parts.append(buf)
        res.append((e[0], parse_bound(parts[0]), parse_bound(parts[1]), e[-1]))
    return res

def compare(c, r):
    exp = c["exp"]
    if r is None: return False, "no output"
    if isinstance(exp, tuple) and len(exp) >= 2 and exp[0] == ERRK:
        if r[0] == "ERR" and r[2] == exp[1] and (len(exp) < 3 or r[1] == exp[2]): return True, ""
        return False, "expected error %r got %r" % (exp[1:], r)
    if exp is None and not (isinstance(exp, tuple)):
        # NULL result expected (strict NULL arg or bounce rate of empty)
        if r[0] == "OK" and r[1] is None: return True, ""
        return False, "expected NULL got %r" % (r,)
    if r[0] == "ERR": return False, "unexpected error %s %s" % (r[1], r[2])
    t = r[1]
    k = c["kind"]
    if t is None: return False, "got NULL"
    try:
        if k == "int": return (int(t) == exp), "exp %r got %s" % (exp, t)
        if k == "bool1": return ((t in ("t", "true", True)) == exp), "exp %r got %s" % (exp, t)
        if k == "float": return feq(exp, float(t)), "exp %r got %s" % (exp, t)
        if k == "text": return (t == exp), "exp %r got %r" % (exp, t)
        if k == "fusec":
            arr = parse_pg_array_text(t)
            if len(arr) != len(exp): return False, "len exp %r got %s" % (exp, t)
            for e, a in zip(exp, arr):
                if not feq(e / 1e6, float(a)): return False, "exp %r got %s" % (exp, t)
            return True, ""
        if k in ("intarr", "intarr_null"):
            arr = parse_pg_array_text(t)
            got = [None if a is None else int(a) for a in arr]
            return got == list(exp), "exp %r got %s" % (exp, t)
        if k == "floatarr":
            arr = parse_pg_array_text(t)
            if len(arr) != len(exp): return False, "len exp %r got %s" % (exp, t)
            for e, a in zip(exp, arr):
                if not feq(e, float(a)): return False, "exp %r got %s" % (exp, t)
            return True, ""
        if k == "bool":
            arr = parse_pg_array_text(t)
            got = [a == "t" for a in arr]
            return got == list(exp), "exp %r got %s" % (exp, t)
        if k == "textarr":
            got = parse_pg_array_text(t)
            return got == list(exp), "exp %r got %s" % (exp, t)
        if k == "bounds":
            got = parse_ranges(t)
            if len(got) != len(exp): return False, "len exp %r got %s" % (exp, t)
            for (s, e), g in zip(exp, got):
                if g == "empty" or g[0] != "[" or g[3] != "]" or g[1] != s or g[2] != e:
                    return False, "exp %r got %s" % (exp, t)
            return True, ""
    except Exception as ex:
        return False, "compare error %s on %r" % (ex, t)
    return False, "unknown kind"

results = {}
schemas = []
if A.rust_schema and A.rust_schema != "none": schemas.append(("rust", A.rust_schema))
schemas.append(("portable", A.port_schema))
errs = {}
for label, sch in schemas:
    results[label], errs[label] = run(sch)

from collections import OrderedDict
agg = OrderedDict(); fails = []
for i, c in enumerate(cases):
    fn = c["fn"]
    s = agg.setdefault(fn, dict(cases=0, py_rust=0, py_port=0, rust_port=0))
    s["cases"] += 1
    pr = results["portable"].get(i)
    okp, np_ = compare(c, pr)
    if okp: s["py_port"] += 1
    else: fails.append(("py_vs_portable", fn, c["key"], np_, c["sql"](A.port_schema)))
    if "rust" in results:
        rr = results["rust"].get(i)
        okr, nr = compare(c, rr)
        if okr: s["py_rust"] += 1
        else: fails.append(("py_vs_rust", fn, c["key"], nr, c["sql"]("rust")))
        if rr == pr: s["rust_port"] += 1
        else: fails.append(("rust_vs_portable", fn, c["key"], "rust=%r portable=%r" % (rr, pr), c["sql"](A.port_schema)))

os.makedirs(A.outdir, exist_ok=True)
hr = "rust" in results
with open(os.path.join(A.outdir, "oracle_%s_summary.tsv" % A.tag), "w") as f:
    f.write("function\tcases\tpy_vs_rust_pass\tpy_vs_portable_pass\trust_vs_portable_identical\n")
    tot = dict(cases=0, py_rust=0, py_port=0, rust_port=0)
    for fn, s in agg.items():
        for k in tot: tot[k] += s[k]
        f.write("%s\t%d\t%s\t%d\t%s\n" % (fn, s["cases"], s["py_rust"] if hr else "n/a", s["py_port"], s["rust_port"] if hr else "n/a"))
    f.write("TOTAL\t%d\t%s\t%d\t%s\n" % (tot["cases"], tot["py_rust"] if hr else "n/a", tot["py_port"], tot["rust_port"] if hr else "n/a"))
with open(os.path.join(A.outdir, "oracle_%s_failures.tsv" % A.tag), "w") as f:
    f.write("comparison\tfunction\tcase\tnote\tsql\n")
    for r in fails: f.write("\t".join(str(x).replace("\t", " ").replace("\n", " ") for x in r) + "\n")
with open(os.path.join(A.outdir, "oracle_%s_cases.json" % A.tag), "w") as f:
    json.dump([dict(i=i, fn=c["fn"], key=c["key"], sql=c["sql"]("<schema>"), expected=str(c["exp"]),
                    rust=results.get("rust", {}).get(i), portable=results["portable"].get(i)) for i, c in enumerate(cases)], f, indent=0, default=str, ensure_ascii=False)
print("cases:", len(cases), "py_vs_portable:", tot["py_port"], "py_vs_rust:", tot["py_rust"] if hr else "n/a", "rust_vs_portable:", tot["rust_port"] if hr else "n/a", "failure rows:", len(fails))
