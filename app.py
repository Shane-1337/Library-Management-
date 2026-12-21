"""Web front end for university_library.py.  Run: python app.py  ->  http://127.0.0.1:5000"""
import io, os, secrets, tempfile, threading, zipfile
from flask import Flask, abort, flash, g, redirect, render_template_string, request, send_file, session, url_for
import university_library as ul

app = Flask(__name__)
app.secret_key = secrets.token_hex(16)
DATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "library_data.json")
lock = threading.Lock()

@app.before_request
def load():
    lock.acquire()
    g.locked = True
    g.lib = ul.Library(DATA)
    g.lib.save()
    session.setdefault("csrf", secrets.token_hex(16))
    if request.method == "POST" and request.form.get("csrf") != session["csrf"]:
        abort(400)

@app.teardown_request
def unload(_):
    if g.pop("locked", False):
        lock.release()

BASE = """<!doctype html><html lang=en><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1"><title>University Library</title>
<style>
:root{--ink:#14302b;--paper:#f3f6f5;--line:#c9d6d2;--green:#1d6b58;--stamp:#a3263a}
*{box-sizing:border-box}body{margin:0;font:15px/1.5 system-ui,sans-serif;background:var(--paper);color:var(--ink)}
header{background:var(--ink);color:#fff;padding:12px 20px;display:flex;gap:18px;flex-wrap:wrap;align-items:center}
header b{font:700 20px Georgia,serif;margin-right:auto}header a{color:#fff}
main{max-width:1100px;margin:auto;padding:20px}h1,h2{font-family:Georgia,serif;margin:18px 0 8px}
.grid{display:grid;gap:16px;grid-template-columns:repeat(auto-fit,minmax(260px,1fr))}
.box{background:#fff;border:1px solid var(--line);border-top:3px solid var(--green);padding:14px}
.num{font:700 34px Georgia,serif}.scroll{overflow-x:auto;background:#fff;border:1px solid var(--line)}
table{border-collapse:collapse;width:100%}td,th{text-align:left;padding:8px 10px;border-bottom:1px solid var(--line)}
input,select{width:100%;padding:8px;margin:4px 0;border:1px solid var(--line);font:inherit}
button{background:var(--green);color:#fff;border:0;padding:8px 16px;font:inherit;cursor:pointer}
.msg{padding:10px 14px;background:#dff0e8;border-left:4px solid var(--green)}.err,.late{color:var(--stamp)}
.err{background:#fbe9ec;border-left-color:var(--stamp)}.bar{height:10px;background:var(--green)}
</style><header><b>University Library</b><a href="{{url_for('catalogue')}}">Catalogue</a>
<a href="{{url_for('member')}}">My account</a>
<a href="{{url_for('dashboard')}}">Librarian</a>{% if session.mid or session.staff %}<a href="{{url_for('logout')}}">Log out</a>{% endif %}</header>
<main>{% for c,m in get_flashed_messages(with_categories=true) %}<p class="msg {{c}}">{{m}}</p>{% endfor %}"""

def page(body, **kw):
    return render_template_string(BASE + body + "</main>", lib=g.lib, fmt=ul.fmt, today=ul.today(), **kw)

def act(fn, back):
    try:
        flash(fn(), "ok")
        g.lib.save()
    except ul.LibraryError as e:
        flash(str(e), "err")
    except (ValueError, KeyError):
        flash("Check the form: a field is missing or not a valid number.", "err")
    return redirect(back)

CSRF = '<input type=hidden name=csrf value="{{session.csrf}}">'

@app.route("/")
def catalogue():
    q = request.args.get("q", "")
    titles = sorted(g.lib.search(q), key=lambda t: (t.subject, t.title))
    return page("""<h1>Catalogue</h1><form><input name=q value="{{q}}" placeholder="Title, author, subject, call number or ISBN"><button>Search</button></form>
<div class=scroll><table><tr><th>Title<th>Author<th>Subject<th>Call no.<th>Availability</tr>
{% for t in titles %}<tr><td><a href="{{url_for('title',cat=t.cat_no)}}">{{t.title}}</a><td>{{t.author}}<td>{{t.subject}}<td>{{t.call_no}}<td>{{t.availability_text()}}</tr>
{% else %}<tr><td colspan=5>No match. Try a shorter word.</tr>{% endfor %}</table></div>""", titles=titles, q=q)

@app.route("/title/<cat>", methods=["GET", "POST"])
def title(cat):
    if cat not in g.lib.titles:
        abort(404)
    if request.method == "POST":
        if not session.get("mid"):
            return redirect(url_for("member"))
        return act(lambda: g.lib.reserve(cat, session["mid"]), request.path)
    return page("""<h1>{{t.title}}</h1><p>{{t.author}} ({{t.call_no}}, {{t.cat_no}})</p>
<div class=scroll><table><tr><th>Accession no.<th>Status<th>Due</tr>{% for c in t.copies %}{% set l=lib.loan_for_copy(c.acc_no) %}
<tr><td>{{c.acc_no}}<td>{{c.status}}<td>{{fmt(l.due_date) if l else '-'}}</tr>{% endfor %}</table></div>
<p>{{lib.waiting_reservations(t.cat_no)|length}} waiting in the queue.</p>
<form method=post>""" + CSRF + "<button>Reserve this title</button></form>", t=g.lib.titles[cat])

@app.route("/member", methods=["GET", "POST"])
def member():
    lib, mid = g.lib, session.get("mid")
    if request.method == "POST":
        f = request.form
        if f["do"] == "login":
            try:
                session["mid"] = lib.get_member(f["id"]).member_id
            except ul.LibraryError as e:
                flash(str(e), "err")
        elif mid and f["do"] == "renew":
            return act(lambda: lib.renew(f["id"], mid), request.path)
        elif mid and f["do"] == "cancel":
            return act(lambda: lib.cancel_reservation(f["id"], mid), request.path)
        return redirect(request.path)
    if not mid:
        return page("<div class=box><h2>Member login</h2><form method=post>" + CSRF +
                    "<input type=hidden name=do value=login><input name=id placeholder='Member ID, e.g. STU001' required><button>Log in</button></form></div>")
    res = [r for r in lib.reservations if r.member_id == mid and r.status in ("Waiting", "Ready")]
    return page("""<h1>{{m.name}}</h1><p>{{m.mtype}}, {{m.department}}. Fines due: Rs.{{'%.0f'%lib.fines_total(m.member_id)}}</p>
{% for t,c in lib.ready_holds(m.member_id) %}<p class=msg>{{t.title}} is ready. Collect by {{fmt(c.hold_until)}}.</p>{% endfor %}
<h2>My loans</h2><div class=scroll><table>{% for l in lib.active_loans(m.member_id) %}<tr><td>{{lib.find_copy(l.acc_no)[0].title}}
<td class="{{'late' if l.overdue_days()}}">Due {{fmt(l.due_date)}}<td><form method=post>""" + CSRF + """<input type=hidden name=id value={{l.loan_id}}><button name=do value=renew>Renew</button></form></tr>
{% else %}<tr><td>No books on loan.</tr>{% endfor %}</table></div>
<h2>My reservations</h2><div class=scroll><table>{% for r in res %}<tr><td>{{lib.titles[r.cat_no].title}}<td>{{r.status}}<td><form method=post>""" + CSRF + """<input type=hidden name=id value={{r.res_id}}><button name=do value=cancel>Cancel</button></form></tr>
{% else %}<tr><td>None. Open a title in the catalogue to reserve it.</tr>{% endfor %}</table></div>""", m=lib.members[mid], res=res)

# name: (button label, [(field, label)], function)
ACTIONS = {
    "issue": ("Issue book", [("a", "Accession no."), ("m", "Member ID")], lambda l, f: l.issue(f["a"], f["m"])),
    "return": ("Return book", [("a", "Accession no.")], lambda l, f: l.return_copy(f["a"])),
    "pay": ("Collect fine", [("m", "Member ID")], lambda l, f: l.pay_fines(f["m"])),
    "register": ("Register member", [("n", "Full name"), ("type", "Member type"), ("d", "Department")],
                 lambda l, f: l.register_member(f["n"], f["type"], f["d"])),
    "add": ("Add title", [("t", "Title"), ("au", "Author(s)"), ("s", "Subject"), ("c", "Call number"), ("i", "ISBN-13 (optional)"),
            ("y", "Year (optional)"), ("p", "Price (Rs.)"), ("n", "Copies"), ("ref", "Lending")],
            lambda l, f: l.add_title(f["t"], f["au"], f["s"], f["c"], f["i"], f["y"], positive(f["p"]), f["ref"] == "Reference only", int(f["n"]))),
    "copies": ("Add copies", [("c", "Catalogue no."), ("n", "How many")], lambda l, f: l.add_copies(f["c"], int(positive(f["n"])))),
    "withdraw": ("Withdraw copy", [("a", "Accession no.")], lambda l, f: l.withdraw_copy(f["a"])),
    "lost": ("Mark as lost", [("a", "Accession no.")], lambda l, f: l.mark_lost(f["a"])),
}

def positive(v):
    x = float(v)
    if not 0 <= x < 1_000_000:
        raise ValueError
    return x

@app.route("/librarian", methods=["GET", "POST"])
def dashboard():
    lib = g.lib
    if request.method == "POST":
        f = request.form
        if f["do"] == "login":
            if f["pw"] == ul.LIBRARIAN_PASSWORD:
                session["staff"] = True
            else:
                flash("Wrong password.", "err")
        elif session.get("staff") and f["do"] in ACTIONS:
            return act(lambda: ACTIONS[f["do"]][2](lib, f), request.path)
        return redirect(request.path)
    if not session.get("staff"):
        return page("<div class=box><h2>Librarian login</h2><form method=post>" + CSRF +
                    "<input type=hidden name=do value=login><input type=password name=pw placeholder=Password required><button>Log in</button></form></div>")
    copies = [c for t in lib.titles.values() for c in t.circulating()]
    stats = [("Copies", len(copies)), ("On loan", len(lib.active_loans())), ("Overdue", len(lib.overdue_loans())),
             ("Members", len(lib.members)), ("Unpaid fines (Rs.)", f"{sum(x.amount for x in lib.fines if not x.paid):.0f}")]
    subjects = lib.subject_counts().most_common()
    return page("""<h1>Dashboard</h1><div class=grid>{% for k,v in stats %}<div class=box><div class=num>{{v}}</div>{{k}}</div>{% endfor %}</div>
<div class=grid><div><h2>Overdue</h2><div class=box>{% for l in lib.overdue_loans() %}<p class=late>{{lib.find_copy(l.acc_no)[0].title}} ({{l.acc_no}}), {{lib.members[l.member_id].name}}, {{l.overdue_days()}} days</p>{% else %}Nothing overdue.{% endfor %}</div></div>
<div><h2>Hold shelf</h2><div class=box>{% for t,c in lib.hold_shelf() %}<p>{{t.title}} for {{lib.members[c.hold_for].name}} until {{fmt(c.hold_until)}}</p>{% else %}Empty.{% endfor %}</div></div>
<div><h2>Most borrowed</h2><div class=box>{% for t,n in lib.popular_titles() %}<p>{{t.title}}: {{n}}</p>{% else %}No loans yet.{% endfor %}</div></div>
<div><h2>Copies per subject</h2><div class=box>{% for s,n in subjects %}{{s}} ({{n}})<div class=bar style="width:{{100*n/subjects[0][1]}}%"></div>{% endfor %}</div></div></div>
<h2>Desk</h2><div class=grid>{% for key,a in actions.items() %}<form method=post class=box><b>{{a[0]}}</b>""" + CSRF + """
{% for name,label in a[1] %}{% if name=='type' %}<select name=type aria-label="{{label}}">{% for p in policies %}<option>{{p}}{% endfor %}</select>
{% elif name=='ref' %}<select name=ref aria-label="{{label}}"><option>Can be borrowed<option>Reference only</select>
{% else %}<input name={{name}} placeholder="{{label}}" aria-label="{{label}}" {{'' if 'optional' in label else 'required'}}>{% endif %}{% endfor %}
<button name=do value={{key}}>{{a[0]}}</button></form>{% endfor %}</div>
<h2>Members</h2><div class=scroll><table><tr><th>ID<th>Name<th>Type<th>Loans<th>Fines (Rs.)</tr>{% for m in lib.members.values() %}
<tr><td>{{m.member_id}}<td>{{m.name}}<td>{{m.mtype}}<td>{{lib.active_loans(m.member_id)|length}}<td>{{'%.0f'%lib.fines_total(m.member_id)}}</tr>{% endfor %}</table></div>
<p><a href="{{url_for('export')}}">Download all records as CSV</a></p>""", stats=stats, subjects=subjects, actions=ACTIONS, policies=ul.POLICIES)

@app.route("/export")
def export():
    if not session.get("staff"):
        abort(403)
    buf, old = io.BytesIO(), os.getcwd()
    with tempfile.TemporaryDirectory() as tmp:
        try:
            os.chdir(tmp)
            g.lib.export_csv()
            with zipfile.ZipFile(buf, "w") as z:
                for name in os.listdir():
                    z.write(name)
        finally:
            os.chdir(old)
    buf.seek(0)
    return send_file(buf, as_attachment=True, download_name="library_csv.zip")

@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("catalogue"))

if __name__ == "__main__":
    app.run()
