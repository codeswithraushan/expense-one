from flask import Flask, render_template, request, redirect, jsonify, session, send_file
import os
import sqlite3
from functools import wraps
import csv
import io
import hashlib
from dotenv import load_dotenv

load_dotenv()

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "please-set-SECRET_KEY")

DB_PATH = os.environ.get("DATABASE_PATH", "expense.db")
DEBUG_MODE = os.environ.get("DEBUG", "false").lower() == "true"
HOST = os.environ.get("HOST", "0.0.0.0")
PORT = int(os.environ.get("PORT", 5000))

# Database connection
def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

# Hash password
def hash_password(password):
    return hashlib.sha256(password.encode()).hexdigest()

# Initialize database with complete schema
def init_db():
    conn = get_db()
    
    # Users table
    conn.execute("""
    CREATE TABLE IF NOT EXISTS users (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        username TEXT UNIQUE NOT NULL,
        password TEXT NOT NULL,
        created_date TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )
    """)
    
    # Group table
    conn.execute("""
    CREATE TABLE IF NOT EXISTS groups (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        created_by INTEGER NOT NULL,
        created_date TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY(created_by) REFERENCES users(id)
    )
    """)
    
    # Group members
    conn.execute("""
    CREATE TABLE IF NOT EXISTS group_members (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        group_id INTEGER NOT NULL,
        user_id INTEGER NOT NULL,
        joined_date TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY(group_id) REFERENCES groups(id),
        FOREIGN KEY(user_id) REFERENCES users(id),
        UNIQUE(group_id, user_id)
    )
    """)
    
    # Expenses table
    conn.execute("""
    CREATE TABLE IF NOT EXISTS expenses (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        group_id INTEGER NOT NULL,
        paid_by INTEGER NOT NULL,
        amount REAL NOT NULL,
        description TEXT,
        category TEXT DEFAULT 'Other',
        date_added TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY(group_id) REFERENCES groups(id),
        FOREIGN KEY(paid_by) REFERENCES users(id)
    )
    """)
    
    # Settlements
    conn.execute("""
    CREATE TABLE IF NOT EXISTS settlements (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        group_id INTEGER NOT NULL,
        from_user INTEGER NOT NULL,
        to_user INTEGER NOT NULL,
        amount REAL NOT NULL,
        settled_date TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY(group_id) REFERENCES groups(id),
        FOREIGN KEY(from_user) REFERENCES users(id),
        FOREIGN KEY(to_user) REFERENCES users(id)
    )
    """)
    
    conn.commit()
    conn.close()

# Initialize database on startup
init_db()

# Login required decorator
def login_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if 'user_id' not in session:
            return redirect('/login')
        return f(*args, **kwargs)
    return decorated_function

# Authentication routes
@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        username = request.form["username"]
        password = request.form["password"]
        
        conn = get_db()
        try:
            conn.execute(
                "INSERT INTO users (username, password) VALUES (?, ?)",
                (username, hash_password(password))
            )
            conn.commit()
            conn.close()
            return redirect("/login")
        except sqlite3.IntegrityError:
            conn.close()
            return render_template("register.html", error="Username already exists")
    
    return render_template("register.html")

@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        username = request.form["username"]
        password = request.form["password"]
        
        conn = get_db()
        user = conn.execute(
            "SELECT * FROM users WHERE username = ? AND password = ?",
            (username, hash_password(password))
        ).fetchone()
        conn.close()
        
        if user:
            session['user_id'] = user['id']
            session['username'] = user['username']
            return redirect("/dashboard")
        else:
            return render_template("login.html", error="Invalid credentials")
    
    return render_template("login.html")

@app.route("/logout")
def logout():
    session.clear()
    return redirect("/login")

@app.route("/dashboard")
@login_required
def dashboard():
    conn = get_db()
    
    # Get user's groups
    groups = conn.execute("""
        SELECT g.* FROM groups g
        JOIN group_members gm ON g.id = gm.group_id
        WHERE gm.user_id = ?
    """, (session['user_id'],)).fetchall()
    
    conn.close()
    return render_template("dashboard.html", groups=groups)

@app.route("/group/create", methods=["GET", "POST"])
@login_required
def create_group():
    if request.method == "POST":
        group_name = request.form["group_name"]
        
        conn = get_db()
        cursor = conn.execute(
            "INSERT INTO groups (name, created_by) VALUES (?, ?)",
            (group_name, session['user_id'])
        )
        group_id = cursor.lastrowid
        
        conn.execute(
            "INSERT INTO group_members (group_id, user_id) VALUES (?, ?)",
            (group_id, session['user_id'])
        )
        conn.commit()
        conn.close()
        
        return redirect(f"/group/{group_id}")
    
    return render_template("create_group.html")

@app.route("/group/<int:group_id>", methods=["GET", "POST"])
@login_required
def group_detail(group_id):
    conn = get_db()
    
    # Check if user is member
    is_member = conn.execute(
        "SELECT * FROM group_members WHERE group_id = ? AND user_id = ?",
        (group_id, session['user_id'])
    ).fetchone()
    
    if not is_member:
        conn.close()
        return "Access denied", 403
    
    group = conn.execute("SELECT * FROM groups WHERE id = ?", (group_id,)).fetchone()
    
    if request.method == "POST":
        amount = float(request.form["amount"])
        description = request.form.get("description", "")
        category = request.form.get("category", "Other")
        
        conn.execute(
            "INSERT INTO expenses (group_id, paid_by, amount, description, category) VALUES (?, ?, ?, ?, ?)",
            (group_id, session['user_id'], amount, description, category)
        )
        conn.commit()
    
    # Get members
    members = conn.execute("""
        SELECT u.* FROM users u
        JOIN group_members gm ON u.id = gm.user_id
        WHERE gm.group_id = ?
    """, (group_id,)).fetchall()
    
    # Get expenses
    expenses = conn.execute("""
        SELECT e.*, u.username FROM expenses e
        JOIN users u ON e.paid_by = u.id
        WHERE e.group_id = ?
        ORDER BY e.date_added DESC
    """, (group_id,)).fetchall()
    
    # Calculate balances
    balances = calculate_balances(group_id, conn)
    
    conn.close()
    return render_template("group_detail.html", 
                           group=group, 
                           expenses=expenses, 
                           members=members,
                           balances=balances,
                           current_user=session['username'])

@app.route("/group/<int:group_id>/add-member", methods=["GET", "POST"])
@login_required
def add_member(group_id):
    conn = get_db()
    
    # Check if user is member
    is_member = conn.execute(
        "SELECT * FROM group_members WHERE group_id = ? AND user_id = ?",
        (group_id, session['user_id'])
    ).fetchone()
    
    if not is_member:
        conn.close()
        return "Access denied", 403
    
    error = None
    success = None
    
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        
        if not username:
            error = "Please enter a username"
        else:
            # Find user by username
            user = conn.execute(
                "SELECT id FROM users WHERE username = ?",
                (username,)
            ).fetchone()
            
            if not user:
                error = f"User '{username}' not found"
            else:
                # Check if already member
                existing = conn.execute(
                    "SELECT * FROM group_members WHERE group_id = ? AND user_id = ?",
                    (group_id, user['id'])
                ).fetchone()
                
                if existing:
                    error = f"{username} is already a member of this group"
                else:
                    try:
                        conn.execute(
                            "INSERT INTO group_members (group_id, user_id) VALUES (?, ?)",
                            (group_id, user['id'])
                        )
                        conn.commit()
                        success = f"✓ {username} has been added to the group!"
                    except Exception as e:
                        error = f"Error adding member: {str(e)}"
    
    # Get group
    group = conn.execute("SELECT * FROM groups WHERE id = ?", (group_id,)).fetchone()
    
    # Get current members
    members = conn.execute("""
        SELECT u.* FROM users u
        JOIN group_members gm ON u.id = gm.user_id
        WHERE gm.group_id = ?
        ORDER BY u.username
    """, (group_id,)).fetchall()
    
    conn.close()
    
    return render_template("add_member.html",
                           group=group,
                           members=members,
                           error=error,
                           success=success)

def calculate_balances(group_id, conn):
    """Calculate who owes whom"""
    expenses = conn.execute(
        "SELECT * FROM expenses WHERE group_id = ?",
        (group_id,)
    ).fetchall()
    
    members = conn.execute("""
        SELECT u.id, u.username FROM users u
        JOIN group_members gm ON u.id = gm.user_id
        WHERE gm.group_id = ?
    """, (group_id,)).fetchall()
    
    member_count = len(members)
    if member_count == 0:
        return {}
    
    # Calculate total per person
    person_paid = {m['id']: 0 for m in members}
    for exp in expenses:
        person_paid[exp['paid_by']] += exp['amount']
    
    total = sum([e['amount'] for e in expenses])
    per_person = total / member_count
    
    # Calculate balance
    balances = {}
    for m in members:
        balances[m['username']] = person_paid[m['id']] - per_person
    
    return balances

@app.route("/group/<int:group_id>/settle", methods=["GET", "POST"])
@login_required
def settle_up(group_id):
    conn = get_db()
    
    if request.method == "POST":
        from_user = session['user_id']
        to_user = int(request.form["to_user"])
        amount = float(request.form["amount"])
        
        conn.execute(
            "INSERT INTO settlements (group_id, from_user, to_user, amount) VALUES (?, ?, ?, ?)",
            (group_id, from_user, to_user, amount)
        )
        conn.commit()
        conn.close()
        
        return redirect(f"/group/{group_id}")
    
    # Get members and balances
    members = conn.execute("""
        SELECT u.* FROM users u
        JOIN group_members gm ON u.id = gm.user_id
        WHERE gm.group_id = ?
    """, (group_id,)).fetchall()
    
    balances = calculate_balances(group_id, conn)
    conn.close()
    
    return render_template("settle_up.html", 
                           group_id=group_id, 
                           members=members, 
                           balances=balances,
                           current_user=session['username'])

@app.route("/group/<int:group_id>/export")
@login_required
def export_csv(group_id):
    conn = get_db()
    
    expenses = conn.execute("""
        SELECT e.*, u.username FROM expenses e
        JOIN users u ON e.paid_by = u.id
        WHERE e.group_id = ?
        ORDER BY e.date_added DESC
    """, (group_id,)).fetchall()
    
    group = conn.execute("SELECT name FROM groups WHERE id = ?", (group_id,)).fetchone()
    conn.close()
    
    # Create CSV
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(['Date', 'Paid By', 'Amount', 'Category', 'Description'])
    
    for exp in expenses:
        writer.writerow([
            exp['date_added'],
            exp['username'],
            exp['amount'],
            exp['category'],
            exp['description']
        ])
    
    output.seek(0)
    return send_file(
        io.BytesIO(output.getvalue().encode()),
        mimetype="text/csv",
        as_attachment=True,
        download_name=f"{group['name']}_expenses.csv"
    )

@app.route("/group/<int:group_id>/delete/<int:expense_id>", methods=["POST"])
@login_required
def delete_expense(group_id, expense_id):
    conn = get_db()
    expense = conn.execute("SELECT * FROM expenses WHERE id = ?", (expense_id,)).fetchone()
    
    if expense['paid_by'] != session['user_id']:
        conn.close()
        return "Unauthorized", 403
    
    conn.execute("DELETE FROM expenses WHERE id = ?", (expense_id,))
    conn.commit()
    conn.close()
    
    return redirect(f"/group/{group_id}")

# Root redirect
@app.route("/")
def index():
    if 'user_id' in session:
        return redirect("/dashboard")
    return redirect("/login")

if __name__ == "__main__":
    app.run(host=HOST, port=PORT, debug=DEBUG_MODE)