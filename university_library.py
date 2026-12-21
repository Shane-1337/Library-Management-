"""
University Library Management System
====================================
A console library system modelled on how a university library works.

  * Catalogue of titles, each with one or more physical copies
    (accession numbers), call numbers, optional ISBN, reference-only books
  * Member categories (Student / Research Scholar / Faculty / Staff), each with
    its own loan limit, loan period, renewals and fine rate
  * Issue, return, renew, reserve (hold queue + hold shelf), lost books
  * Overdue fines, which must be cleared before a member can borrow again
  * Public catalogue search (OPAC), Member self-service portal, Librarian desk
  * Reports (overdue, most borrowed, hold shelf, subject chart) and CSV export
  * Everything is saved automatically to library_data.json

Only the Python standard library is needed (matplotlib is used for the chart
if it is installed, otherwise a text chart is shown).
"""
import csv
import json
import os
import re
from collections import Counter
from datetime import date, timedelta

# ----------------------------------------------------------------------------
# Library rules (change these to match your own university's policy)
# ----------------------------------------------------------------------------
DATA_FILE = "library_data.json"
LIBRARIAN_PASSWORD = "admin123"      # demo only - change before real use

HOLD_DAYS = 3                        # days a reserved book is kept on the hold shelf
LOST_PROCESSING_FEE = 100            # Rs., added to the book price for a lost book
FINE_CAP = 500                       # Rs., maximum overdue fine for one loan

POLICIES = {
    "Student":          {"prefix": "STU", "limit": 3,  "days": 14, "fine": 2, "renewals": 1},
    "Research Scholar": {"prefix": "RSC", "limit": 6,  "days": 30, "fine": 2, "renewals": 2},
    "Faculty":          {"prefix": "FAC", "limit": 10, "days": 60, "fine": 1, "renewals": 2},
    "Staff":            {"prefix": "STF", "limit": 4,  "days": 21, "fine": 2, "renewals": 1},
}
MEMBER_ID_RE = re.compile(r"^(STU|RSC|FAC|STF)\d{3}$")

# Demo data used only the first time the program runs.
# Call numbers and prices are illustrative placeholders - replace with real ones.
SEED_TITLES = [
    # title, author, subject, call number, price (Rs.), copies, reference-only
    ("Introduction to Algorithms", "Cormen, Leiserson, Rivest, Stein", "Computer Science", "005.1 COR", 1200, 3, False),
    ("Python Crash Course", "Eric Matthes", "Computer Science", "005.133 MAT", 800, 2, False),
    ("Artificial Intelligence: A Modern Approach", "Stuart Russell, Peter Norvig", "Computer Science", "006.3 RUS", 1500, 2, False),
    ("Database System Concepts", "Silberschatz, Korth, Sudarshan", "Computer Science", "005.74 SIL", 900, 2, False),
    ("Principles of Marketing", "Philip Kotler, Gary Armstrong", "Management", "658.8 KOT", 700, 2, False),
    ("Financial Management", "I. M. Pandey", "Management", "658.15 PAN", 600, 2, False),
    ("Principles of Economics", "N. Gregory Mankiw", "Economics", "330 MAN", 900, 2, False),
    ("Research Methodology: Methods and Techniques", "C. R. Kothari", "Research Methods", "001.42 KOT", 450, 3, False),
    ("Higher Engineering Mathematics", "B. S. Grewal", "Engineering and Mathematics", "510 GRE", 700, 2, False),
    ("Campbell Biology", "Urry, Cain, Wasserman and others", "Life Sciences", "570 URR", 2500, 1, False),
    ("Introduction to the Constitution of India", "Durga Das Basu", "Law", "342.54 BAS", 800, 1, False),
    ("India After Gandhi", "Ramachandra Guha", "History", "954.04 GUH", 600, 1, False),
    ("Wings of Fire", "A. P. J. Abdul Kalam", "Biography", "920 KAL", 300, 2, False),
    ("Oxford Advanced Learner's Dictionary", "A. S. Hornby", "English and Communication", "423 HOR", 1000, 1, True),
]
SEED_MEMBERS = [
    ("Anjali Menon", "Student", "BCA"),
    ("Rahul Nair", "Research Scholar", "Computer Science"),
    ("Dr. Meera Pillai", "Faculty", "Management"),
    ("Suresh Kumar", "Staff", "Administration"),
]

DATE_FIELDS = {"issue_date", "due_date", "return_date", "fine_date",
               "paid_date", "res_date", "hold_until"}


# ----------------------------------------------------------------------------
# Small helpers
# ----------------------------------------------------------------------------
class LibraryError(Exception):
    """A rule of the library was broken; the message is shown to the user."""


def today():
    return date.today()


def fmt(d):
    return d.strftime("%d %b %Y") if d else "-"


def to_plain(obj):
    return {k: (v.isoformat() if isinstance(v, date) else v) for k, v in vars(obj).items()}


def from_plain(cls, data):
    return cls(**{k: (date.fromisoformat(v) if k in DATE_FIELDS and v else v)
                  for k, v in data.items()})


def valid_isbn13(isbn):
    if not re.fullmatch(r"\d{13}", isbn):
        return False
    total = sum(int(d) * (1 if i % 2 == 0 else 3) for i, d in enumerate(isbn))
    return total % 10 == 0


# ----------------------------------------------------------------------------
# Data classes
# ----------------------------------------------------------------------------
class Copy:
    """One physical copy of a title, identified by its accession number."""

    def __init__(self, acc_no, status="Available", hold_for=None, hold_until=None):
        self.acc_no = acc_no
        self.status = status          # Available / On Loan / On Hold / Lost / Withdrawn
        self.hold_for = hold_for
        self.hold_until = hold_until


class Title:
    """A catalogue entry (one book), which may have several copies."""

    def __init__(self, cat_no, title, author, subject, call_no, isbn="", year="",
                 price=0.0, reference_only=False, copies=None):
        self.cat_no = cat_no
        self.title = title
        self.author = author
        self.subject = subject
        self.call_no = call_no
        self.isbn = isbn
        self.year = year
        self.price = price
        self.reference_only = reference_only
        self.copies = copies or []

    def circulating(self):
        return [c for c in self.copies if c.status not in ("Lost", "Withdrawn")]

    def available(self):
        return [c for c in self.copies if c.status == "Available"]

    def availability_text(self):
        if self.reference_only:
            return "Reference only"
        return f"{len(self.available())} of {len(self.circulating())} available"


class Member:
    def __init__(self, member_id, name, mtype, department, active=True):
        self.member_id = member_id
        self.name = name
        self.mtype = mtype
        self.department = department
        self.active = active

    @property
    def policy(self):
        return POLICIES[self.mtype]


class Loan:
    def __init__(self, loan_id, acc_no, member_id, issue_date, due_date,
                 return_date=None, renewals=0, status="Active"):
        self.loan_id = loan_id
        self.acc_no = acc_no
        self.member_id = member_id
        self.issue_date = issue_date
        self.due_date = due_date
        self.return_date = return_date
        self.renewals = renewals
        self.status = status          # Active / Returned / Lost

    def overdue_days(self):
        end = self.return_date or today()
        return max(0, (end - self.due_date).days)


class Fine:
    def __init__(self, fine_id, member_id, loan_id, amount, reason, fine_date,
                 paid=False, paid_date=None):
        self.fine_id = fine_id
        self.member_id = member_id
        self.loan_id = loan_id
        self.amount = amount
        self.reason = reason
        self.fine_date = fine_date
        self.paid = paid
        self.paid_date = paid_date


class Reservation:
    def __init__(self, res_id, cat_no, member_id, res_date, status="Waiting"):
        self.res_id = res_id
        self.cat_no = cat_no
        self.member_id = member_id
        self.res_date = res_date
        self.status = status          # Waiting / Ready / Fulfilled / Cancelled / Expired


# ----------------------------------------------------------------------------
# The library itself (all rules live here; no input() or print() calls)
# ----------------------------------------------------------------------------
class Library:
    def __init__(self, data_file=DATA_FILE):
        self.data_file = data_file
        self.titles = {}
        self.members = {}
        self.loans = []
        self.fines = []
        self.reservations = []
        self.counters = {"cat": 0, "acc": 0, "loan": 0, "fine": 0, "res": 0}
        if os.path.exists(data_file):
            self.load()
        else:
            self.seed()
        self.expire_holds()

    # ---- ids, saving, loading ------------------------------------------------
    def next_id(self, key, prefix, width):
        self.counters[key] += 1
        return f"{prefix}{self.counters[key]:0{width}d}"

    def seed(self):
        for title, author, subject, call_no, price, copies, ref in SEED_TITLES:
            self.add_title(title, author, subject, call_no, price=price,
                           copies=copies, reference_only=ref)
        for name, mtype, dept in SEED_MEMBERS:
            self.register_member(name, mtype, dept)

    def save(self):
        titles = []
        for t in self.titles.values():
            d = to_plain(t)
            d["copies"] = [to_plain(c) for c in t.copies]
            titles.append(d)
        data = {
            "counters": self.counters,
            "titles": titles,
            "members": [to_plain(m) for m in self.members.values()],
            "loans": [to_plain(x) for x in self.loans],
            "fines": [to_plain(x) for x in self.fines],
            "reservations": [to_plain(x) for x in self.reservations],
        }
        tmp = self.data_file + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        os.replace(tmp, self.data_file)

    def load(self):
        with open(self.data_file, encoding="utf-8") as f:
            data = json.load(f)
        self.counters = data["counters"]
        for t in data["titles"]:
            t["copies"] = [from_plain(Copy, c) for c in t["copies"]]
            self.titles[t["cat_no"]] = Title(**t)
        for m in data["members"]:
            self.members[m["member_id"]] = Member(**m)
        self.loans = [from_plain(Loan, x) for x in data["loans"]]
        self.fines = [from_plain(Fine, x) for x in data["fines"]]
        self.reservations = [from_plain(Reservation, x) for x in data["reservations"]]

    # ---- lookups -------------------------------------------------------------
    def get_title(self, cat_no):
        t = self.titles.get(cat_no.strip().upper())
        if t is None:
            raise LibraryError("No title with that catalogue number.")
        return t

    def get_member(self, member_id):
        member_id = member_id.strip().upper()
        if not MEMBER_ID_RE.match(member_id):
            raise LibraryError("Invalid member ID. Examples: STU001, RSC001, FAC001, STF001.")
        m = self.members.get(member_id)
        if m is None:
            raise LibraryError("Member not found.")
        return m

    def find_copy(self, acc_no):
        acc_no = acc_no.strip().upper()
        for t in self.titles.values():
            for c in t.copies:
                if c.acc_no == acc_no:
                    return t, c
        raise LibraryError("No copy with that accession number.")

    def active_loans(self, member_id=None):
        return [l for l in self.loans
                if l.status == "Active" and (member_id is None or l.member_id == member_id)]

    def loan_for_copy(self, acc_no):
        return next((l for l in self.active_loans() if l.acc_no == acc_no), None)

    def waiting_reservations(self, cat_no):
        return [r for r in self.reservations if r.cat_no == cat_no and r.status == "Waiting"]

    def ready_reservation(self, cat_no, member_id):
        return next((r for r in self.reservations
                     if r.cat_no == cat_no and r.member_id == member_id and r.status == "Ready"), None)

    def unpaid_fines(self, member_id):
        return [f for f in self.fines if f.member_id == member_id and not f.paid]

    def fines_total(self, member_id):
        return sum(f.amount for f in self.unpaid_fines(member_id))

    def ready_holds(self, member_id):
        out = []
        for t in self.titles.values():
            for c in t.copies:
                if c.status == "On Hold" and c.hold_for == member_id:
                    out.append((t, c))
        return out

    def search(self, text):
        text = text.strip().lower()
        return [t for t in self.titles.values()
                if text in " ".join([t.title, t.author, t.subject, t.call_no, t.isbn]).lower()]

    # ---- catalogue -----------------------------------------------------------
    def add_title(self, title, author, subject, call_no, isbn="", year="",
                  price=0.0, reference_only=False, copies=1):
        isbn = re.sub(r"[-\s]", "", isbn)
        if isbn and not valid_isbn13(isbn):
            raise LibraryError("That is not a valid ISBN-13 (check the digits).")
        if isbn and any(t.isbn == isbn for t in self.titles.values()):
            raise LibraryError("A title with this ISBN is already in the catalogue.")
        if copies < 1:
            raise LibraryError("A title needs at least one copy.")
        cat_no = self.next_id("cat", "CN", 4)
        self.titles[cat_no] = Title(cat_no, title, author, subject, call_no.upper(),
                                    isbn, year, float(price), reference_only)
        self.add_copies(cat_no, copies)
        return f"Added '{title}' as {cat_no} with {copies} cop{'y' if copies == 1 else 'ies'}."

    def add_copies(self, cat_no, count=1):
        t = self.get_title(cat_no)
        new = []
        for _ in range(count):
            copy = Copy(self.next_id("acc", "ACC", 5))
            t.copies.append(copy)
            self._release(t, copy)          # goes straight to the hold queue if anyone is waiting
            new.append(copy.acc_no)
        return f"Added to '{t.title}': {', '.join(new)}"

    def withdraw_copy(self, acc_no):
        t, copy = self.find_copy(acc_no)
        if copy.status != "Available":
            raise LibraryError(f"Only copies on the shelf can be withdrawn (this one is {copy.status}).")
        copy.status = "Withdrawn"
        return f"{copy.acc_no} withdrawn from '{t.title}'."

    # ---- members -------------------------------------------------------------
    def register_member(self, name, mtype, department):
        if mtype not in POLICIES:
            raise LibraryError("Unknown member type.")
        prefix = POLICIES[mtype]["prefix"]
        numbers = [int(m[3:]) for m in self.members if m.startswith(prefix)]
        member_id = f"{prefix}{(max(numbers) + 1 if numbers else 1):03d}"
        self.members[member_id] = Member(member_id, name, mtype, department)
        return f"Registered {name} as {member_id} ({mtype})."

    # ---- circulation ---------------------------------------------------------
    def _release(self, title, copy):
        """A copy has just become free: give it to the next person waiting, or shelve it."""
        queue = self.waiting_reservations(title.cat_no)
        if queue:
            first = queue[0]
            first.status = "Ready"
            copy.status = "On Hold"
            copy.hold_for = first.member_id
            copy.hold_until = today() + timedelta(days=HOLD_DAYS)
        else:
            copy.status = "Available"
            copy.hold_for = None
            copy.hold_until = None

    def expire_holds(self):
        """Release hold-shelf copies that were not collected in time."""
        count = 0
        for t in self.titles.values():
            for c in t.copies:
                if c.status == "On Hold" and c.hold_until and c.hold_until < today():
                    r = self.ready_reservation(t.cat_no, c.hold_for)
                    if r:
                        r.status = "Expired"
                    self._release(t, c)
                    count += 1
        return count

    def issue(self, acc_no, member_id):
        self.expire_holds()
        member = self.get_member(member_id)
        title, copy = self.find_copy(acc_no)
        policy = member.policy
        if not member.active:
            raise LibraryError("This membership is inactive.")
        if title.reference_only:
            raise LibraryError("Reference books are for use inside the library only.")
        if copy.status == "On Loan":
            raise LibraryError("This copy is already on loan.")
        if copy.status in ("Lost", "Withdrawn"):
            raise LibraryError(f"This copy is {copy.status.lower()} and cannot be issued.")
        if copy.status == "On Hold" and copy.hold_for != member.member_id:
            raise LibraryError("This copy is on the hold shelf for another member.")
        owed = self.fines_total(member.member_id)
        if owed > 0:
            raise LibraryError(f"Outstanding fines of Rs.{owed:.0f} must be paid first.")
        loans = self.active_loans(member.member_id)
        if any(l.overdue_days() > 0 for l in loans):
            raise LibraryError("Return your overdue books before borrowing more.")
        if len(loans) >= policy["limit"]:
            raise LibraryError(f"{member.mtype} limit reached ({policy['limit']} books at a time).")
        if any(self.find_copy(l.acc_no)[0] is title for l in loans):
            raise LibraryError("This member already has a copy of this title.")

        reservation = self.ready_reservation(title.cat_no, member.member_id)
        if reservation:
            reservation.status = "Fulfilled"
        copy.status = "On Loan"
        copy.hold_for = None
        copy.hold_until = None
        loan = Loan(self.next_id("loan", "LN", 5), copy.acc_no, member.member_id,
                    today(), today() + timedelta(days=policy["days"]))
        self.loans.append(loan)
        return (f"Issued '{title.title}' ({copy.acc_no}) to {member.name}. "
                f"Due {fmt(loan.due_date)}.")

    def return_copy(self, acc_no):
        title, copy = self.find_copy(acc_no)
        loan = self.loan_for_copy(copy.acc_no)
        if loan is None:
            raise LibraryError("This copy is not currently on loan.")
        member = self.members[loan.member_id]
        loan.return_date = today()
        loan.status = "Returned"
        message = f"'{title.title}' returned by {member.name}."
        days = loan.overdue_days()
        if days:
            amount = min(days * member.policy["fine"], FINE_CAP)
            self.fines.append(Fine(self.next_id("fine", "FN", 4), member.member_id,
                                   loan.loan_id, amount, f"Overdue {days} day(s)", today()))
            message += f" Overdue by {days} day(s): fine Rs.{amount}."
        self._release(title, copy)
        if copy.status == "On Hold":
            holder = self.members[copy.hold_for]
            message += (f" Placed on the hold shelf for {holder.name} "
                        f"until {fmt(copy.hold_until)}.")
        return message

    def renew(self, loan_id, member_id):
        member = self.get_member(member_id)
        loan = next((l for l in self.active_loans(member.member_id)
                     if l.loan_id == loan_id.strip().upper()), None)
        if loan is None:
            raise LibraryError("No active loan with that ID for this member.")
        title, _ = self.find_copy(loan.acc_no)
        if loan.overdue_days() > 0:
            raise LibraryError("Overdue books cannot be renewed. Please return it.")
        if loan.renewals >= member.policy["renewals"]:
            raise LibraryError(f"Renewal limit reached ({member.policy['renewals']}).")
        if self.waiting_reservations(title.cat_no):
            raise LibraryError("Another member has reserved this title, so it cannot be renewed.")
        loan.due_date = today() + timedelta(days=member.policy["days"])
        loan.renewals += 1
        return f"Renewed '{title.title}'. New due date: {fmt(loan.due_date)}."

    def reserve(self, cat_no, member_id):
        self.expire_holds()
        member = self.get_member(member_id)
        title = self.get_title(cat_no)
        if title.reference_only:
            raise LibraryError("Reference books cannot be reserved.")
        if not title.circulating():
            raise LibraryError("The library has no circulating copies of this title.")
        if title.available():
            raise LibraryError("A copy is on the shelf right now - ask at the desk to borrow it.")
        if any(self.find_copy(l.acc_no)[0] is title for l in self.active_loans(member.member_id)):
            raise LibraryError("You already have a copy of this title.")
        if any(r.cat_no == title.cat_no and r.member_id == member.member_id
               and r.status in ("Waiting", "Ready") for r in self.reservations):
            raise LibraryError("You already have a reservation for this title.")
        res = Reservation(self.next_id("res", "RS", 4), title.cat_no, member.member_id, today())
        self.reservations.append(res)
        position = len(self.waiting_reservations(title.cat_no))
        return f"Reserved '{title.title}' ({res.res_id}). You are number {position} in the queue."

    def cancel_reservation(self, res_id, member_id):
        res = next((r for r in self.reservations
                    if r.res_id == res_id.strip().upper() and r.member_id == member_id
                    and r.status in ("Waiting", "Ready")), None)
        if res is None:
            raise LibraryError("No active reservation with that ID.")
        was_ready = res.status == "Ready"
        res.status = "Cancelled"
        if was_ready:
            title = self.get_title(res.cat_no)
            for c in title.copies:
                if c.status == "On Hold" and c.hold_for == member_id:
                    self._release(title, c)
                    break
        return "Reservation cancelled."

    def mark_lost(self, acc_no):
        title, copy = self.find_copy(acc_no)
        if copy.status in ("Lost", "Withdrawn"):
            raise LibraryError(f"This copy is already recorded as {copy.status.lower()}.")
        if copy.status == "On Hold":
            res = self.ready_reservation(title.cat_no, copy.hold_for)
            if res:
                res.status = "Waiting"          # back to the front of the queue
        loan = self.loan_for_copy(copy.acc_no)
        copy.status = "Lost"
        copy.hold_for = None
        copy.hold_until = None
        if loan is None:
            return f"{copy.acc_no} recorded as lost (no member charged)."
        loan.status = "Lost"
        loan.return_date = today()
        amount = title.price + LOST_PROCESSING_FEE
        self.fines.append(Fine(self.next_id("fine", "FN", 4), loan.member_id, loan.loan_id,
                               amount, "Lost book (price + processing fee)", today()))
        member = self.members[loan.member_id]
        return f"{copy.acc_no} lost. {member.name} charged Rs.{amount:.0f}."

    def pay_fines(self, member_id):
        member = self.get_member(member_id)
        unpaid = self.unpaid_fines(member.member_id)
        if not unpaid:
            raise LibraryError("This member has no outstanding fines.")
        total = sum(f.amount for f in unpaid)
        for f in unpaid:
            f.paid = True
            f.paid_date = today()
        return f"Received Rs.{total:.0f} from {member.name} ({len(unpaid)} fine(s) cleared)."

    # ---- reports -------------------------------------------------------------
    def overdue_loans(self):
        return [l for l in self.active_loans() if l.overdue_days() > 0]

    def popular_titles(self, n=5):
        counts = Counter(self.find_copy(l.acc_no)[0] for l in self.loans)
        return counts.most_common(n)

    def hold_shelf(self):
        return [(t, c) for t in self.titles.values() for c in t.copies if c.status == "On Hold"]

    def subject_counts(self):
        counts = Counter()
        for t in self.titles.values():
            counts[t.subject] += len(t.copies)
        return counts

    def export_csv(self):
        rows = [("catalogue.csv", [
            {"cat_no": t.cat_no, "title": t.title, "author": t.author, "subject": t.subject,
             "call_no": t.call_no, "isbn": t.isbn, "acc_no": c.acc_no, "status": c.status}
            for t in self.titles.values() for c in t.copies]),
            ("members.csv", [to_plain(m) for m in self.members.values()]),
            ("loans.csv", [to_plain(l) for l in self.loans]),
            ("fines.csv", [to_plain(f) for f in self.fines]),
            ("reservations.csv", [to_plain(r) for r in self.reservations])]
        names = []
        for name, data in rows:
            if not data:
                continue
            with open(name, "w", newline="", encoding="utf-8") as f:
                writer = csv.DictWriter(f, fieldnames=list(data[0].keys()))
                writer.writeheader()
                writer.writerows(data)
            names.append(name)
        return "Exported: " + ", ".join(names)


# ----------------------------------------------------------------------------
# Console interface
# ----------------------------------------------------------------------------
def ask(prompt, required=True):
    while True:
        value = input(prompt).strip()
        if value or not required:
            return value
        print("This field cannot be empty.")


def ask_int(prompt, minimum=1):
    while True:
        value = input(prompt).strip()
        if value.isdigit() and int(value) >= minimum:
            return int(value)
        print(f"Enter a whole number (minimum {minimum}).")


def ask_price(prompt):
    while True:
        try:
            value = float(input(prompt).strip())
            if value >= 0:
                return value
        except ValueError:
            pass
        print("Enter a valid amount, e.g. 450.")


def ask_yes_no(prompt):
    while True:
        value = input(prompt + " (y/n): ").strip().lower()
        if value in ("y", "n"):
            return value == "y"


def pick(prompt, options):
    for i, option in enumerate(options, 1):
        print(f"  {i}. {option}")
    while True:
        value = input(prompt).strip()
        if value.isdigit() and 1 <= int(value) <= len(options):
            return options[int(value) - 1]
        print("Invalid choice.")


def print_titles(titles):
    if not titles:
        print("No match found.")
        return
    for t in titles:
        print(f"{t.cat_no} | {t.title} | {t.author} | {t.subject} | "
              f"{t.call_no} | {t.availability_text()}")


def print_copies(lib, cat_no):
    t = lib.get_title(cat_no)
    print(f"{t.title} - {t.author}  [{t.call_no}]")
    for c in t.copies:
        extra = f" (for {c.hold_for} until {fmt(c.hold_until)})" if c.status == "On Hold" else ""
        loan = lib.loan_for_copy(c.acc_no)
        if loan:
            extra = f" (due {fmt(loan.due_date)})"
        print(f"  {c.acc_no} | {c.status}{extra}")
    waiting = len(lib.waiting_reservations(t.cat_no))
    if waiting:
        print(f"  {waiting} member(s) waiting in the reservation queue")


def print_loans(lib, member_id):
    member = lib.get_member(member_id)
    loans = lib.active_loans(member.member_id)
    if not loans:
        print("No books on loan.")
        return
    for l in loans:
        title, _ = lib.find_copy(l.acc_no)
        late = l.overdue_days()
        status = f"OVERDUE {late}d" if late else f"{(l.due_date - today()).days}d left"
        print(f"{l.loan_id} | {l.acc_no} | {title.title} | issued {fmt(l.issue_date)} | "
              f"due {fmt(l.due_date)} ({status}) | renewals {l.renewals}/{member.policy['renewals']}")


def print_fines(lib, member_id):
    unpaid = lib.unpaid_fines(member_id)
    if not unpaid:
        print("No outstanding fines.")
        return
    for f in unpaid:
        print(f"{f.fine_id} | Rs.{f.amount:.0f} | {f.reason} | {fmt(f.fine_date)}")
    print(f"Total due: Rs.{lib.fines_total(member_id):.0f}")


def print_reservations(lib, member_id):
    mine = [r for r in lib.reservations
            if r.member_id == member_id and r.status in ("Waiting", "Ready")]
    if not mine:
        print("No active reservations.")
        return
    for r in mine:
        t = lib.get_title(r.cat_no)
        if r.status == "Ready":
            copy = next(c for c in t.copies if c.status == "On Hold" and c.hold_for == member_id)
            note = f"READY - collect {copy.acc_no} by {fmt(copy.hold_until)}"
        else:
            position = lib.waiting_reservations(r.cat_no).index(r) + 1
            note = f"waiting (number {position} in queue)"
        print(f"{r.res_id} | {t.title} | {note}")


def run(lib, action):
    """Run one menu action, show its message, and save the data."""
    try:
        message = action(lib)
        if message:
            print(message)
        lib.save()
    except LibraryError as error:
        print("Error:", error)


def menu_loop(title, items, lib, back_label="Back"):
    while True:
        print(f"\n--- {title} ---")
        for i, (label, _) in enumerate(items, 1):
            print(f"{i}. {label}")
        print(f"0. {back_label}")
        choice = input("Choice: ").strip()
        if choice == "0":
            return
        if choice.isdigit() and 1 <= int(choice) <= len(items):
            run(lib, items[int(choice) - 1][1])
        else:
            print("Invalid choice.")


# ---- public catalogue (OPAC) -------------------------------------------------
def opac_search(lib):
    print_titles(lib.search(ask("Search by title, author, subject, call number or ISBN: ")))


def opac_browse(lib):
    print_titles(sorted(lib.titles.values(), key=lambda t: (t.subject, t.title)))


def opac_copies(lib):
    print_copies(lib, ask("Catalogue number (e.g. CN0001): "))


def catalogue_menu(lib):
    menu_loop("Library Catalogue", [
        ("Search", opac_search),
        ("Browse all titles", opac_browse),
        ("Copy details (availability / due dates)", opac_copies),
    ], lib)


# ---- member portal -----------------------------------------------------------
def member_portal(lib):
    member = lib.get_member(ask("Member ID: "))
    mid = member.member_id
    loans = len(lib.active_loans(mid))
    print(f"\nWelcome, {member.name} ({member.mtype}, {member.department})")
    print(f"Books on loan: {loans}/{member.policy['limit']}   "
          f"Loan period: {member.policy['days']} days   "
          f"Fines due: Rs.{lib.fines_total(mid):.0f}")
    for title, copy in lib.ready_holds(mid):
        print(f"Your reserved book is ready: '{title.title}' ({copy.acc_no}) "
              f"- collect by {fmt(copy.hold_until)}")

    def renew(l):
        print_loans(l, mid)
        return l.renew(ask("Loan ID to renew: "), mid)

    def reserve(l):
        return l.reserve(ask("Catalogue number to reserve: "), mid)

    def cancel(l):
        print_reservations(l, mid)
        return l.cancel_reservation(ask("Reservation ID to cancel: "), mid)

    menu_loop(f"Member portal - {member.name}", [
        ("My loans", lambda l: print_loans(l, mid)),
        ("Renew a book", renew),
        ("Reserve a book that is out on loan", reserve),
        ("My reservations", lambda l: print_reservations(l, mid)),
        ("Cancel a reservation", cancel),
        ("My fines", lambda l: print_fines(l, mid)),
        ("Search catalogue", opac_search),
    ], lib, back_label="Log out")


# ---- librarian desk ----------------------------------------------------------
def lib_add_title(lib):
    title = ask("Title: ")
    author = ask("Author(s): ")
    subject = ask("Subject: ")
    call_no = ask("Call number (e.g. 005.133 MAT): ")
    isbn = ask("ISBN-13 (optional): ", required=False)
    year = ask("Year (optional): ", required=False)
    price = ask_price("Price in Rs. (charged if the book is lost): ")
    reference = ask_yes_no("Reference-only (not lendable)?")
    copies = ask_int("Number of copies: ")
    return lib.add_title(title, author, subject, call_no, isbn, year, price, reference, copies)


def lib_add_copies(lib):
    return lib.add_copies(ask("Catalogue number: "), ask_int("How many copies to add: "))


def lib_withdraw(lib):
    return lib.withdraw_copy(ask("Accession number to withdraw: "))


def lib_register(lib):
    name = ask("Full name: ")
    mtype = pick("Member type: ", list(POLICIES))
    return lib.register_member(name, mtype, ask("Department: "))


def lib_issue(lib):
    return lib.issue(ask("Accession number: "), ask("Member ID: "))


def lib_return(lib):
    return lib.return_copy(ask("Accession number: "))


def lib_lost(lib):
    return lib.mark_lost(ask("Accession number of lost copy: "))


def lib_pay(lib):
    member = lib.get_member(ask("Member ID: "))
    print_fines(lib, member.member_id)
    if lib.unpaid_fines(member.member_id) and ask_yes_no("Collect the full amount now?"):
        return lib.pay_fines(member.member_id)


def report_overdue(lib):
    rows = lib.overdue_loans()
    if not rows:
        print("No overdue books.")
    for l in rows:
        title, _ = lib.find_copy(l.acc_no)
        member = lib.members[l.member_id]
        fine = min(l.overdue_days() * member.policy["fine"], FINE_CAP)
        print(f"{l.loan_id} | {l.acc_no} | {title.title} | {member.member_id} {member.name} | "
              f"due {fmt(l.due_date)} | {l.overdue_days()}d late | fine so far Rs.{fine}")


def report_popular(lib):
    rows = lib.popular_titles()
    if not rows:
        print("No loans recorded yet.")
    for title, count in rows:
        print(f"{count} loan(s) | {title.cat_no} | {title.title} | {title.author}")


def report_hold_shelf(lib):
    rows = lib.hold_shelf()
    if not rows:
        print("The hold shelf is empty.")
    for t, c in rows:
        holder = lib.members[c.hold_for]
        print(f"{c.acc_no} | {t.title} | for {holder.member_id} {holder.name} | until {fmt(c.hold_until)}")


def report_member(lib):
    member = lib.get_member(ask("Member ID: "))
    print(f"{member.member_id} | {member.name} | {member.mtype} | {member.department}")
    print_loans(lib, member.member_id)
    print_reservations(lib, member.member_id)
    print_fines(lib, member.member_id)


def report_chart(lib):
    counts = lib.subject_counts()
    if not counts:
        print("No data to chart.")
        return
    try:
        import matplotlib.pyplot as plt
    except ImportError:
        for subject, n in counts.most_common():
            print(f"{subject:30} {'#' * n} {n}")
        return
    plt.bar(list(counts.keys()), list(counts.values()))
    plt.title("Copies per Subject")
    plt.xlabel("Subject")
    plt.ylabel("Number of copies")
    plt.xticks(rotation=45, ha="right")
    plt.tight_layout()
    plt.show()


def reports_menu(lib):
    menu_loop("Reports", [
        ("Overdue books", report_overdue),
        ("Most borrowed titles", report_popular),
        ("Hold shelf", report_hold_shelf),
        ("Copies per subject (chart)", report_chart),
        ("Member activity", report_member),
        ("Export everything to CSV", lambda l: l.export_csv()),
    ], lib)


def librarian_desk(lib):
    for _ in range(3):
        if input("Librarian password: ").strip() == LIBRARIAN_PASSWORD:
            break
        print("Wrong password.")
    else:
        print("Too many attempts.")
        return
    menu_loop("Librarian desk", [
        ("Issue a book", lib_issue),
        ("Return a book", lib_return),
        ("Collect a fine", lib_pay),
        ("Register a member", lib_register),
        ("Add a new title", lib_add_title),
        ("Add copies to an existing title", lib_add_copies),
        ("Withdraw a copy", lib_withdraw),
        ("Mark a copy as lost", lib_lost),
        ("Search catalogue / copy details", lambda l: (opac_search(l), opac_copies(l))[0]),
        ("Reports and export", reports_menu),
    ], lib, back_label="Log out")


def main():
    lib = Library()
    lib.save()                       # creates the data file on first run
    menu_loop("University Library", [
        ("Search the catalogue", catalogue_menu),
        ("Member login", member_portal),
        ("Librarian login", librarian_desk),
    ], lib, back_label="Exit")
    print("Goodbye!")


if __name__ == "__main__":
    try:
        main()
    except (EOFError, KeyboardInterrupt):
        print("\nGoodbye!")
