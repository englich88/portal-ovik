
import os, json, uuid, re
from datetime import datetime, date
from pathlib import Path
from functools import wraps
from flask import Flask, render_template, request, redirect, url_for, flash, session, abort, send_from_directory
from flask_sqlalchemy import SQLAlchemy
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename
import click

ROOT = Path(__file__).resolve().parent
DATA_DIR = Path(os.getenv("DATA_DIR", "/data"))
UPLOAD_DIR = DATA_DIR / "uploads"
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)

app = Flask(__name__)
app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY")
if not app.config["SECRET_KEY"]:
    raise RuntimeError("Укажите SECRET_KEY в .env")
app.config["SQLALCHEMY_DATABASE_URI"] = os.getenv("DATABASE_URL", "sqlite:///dev.db")
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
app.config["MAX_CONTENT_LENGTH"] = 20 * 1024 * 1024
app.config["UPLOAD_FOLDER"] = str(UPLOAD_DIR)
db = SQLAlchemy(app)

ALLOWED = {"jpg", "jpeg", "png", "webp"}
ROLES = {"admin": "Администратор", "manager": "Руководство", "engineer": "Инженер ОВиК", "worker": "Специалист"}

class User(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(180), nullable=False)
    username = db.Column(db.String(80), unique=True, nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)
    role = db.Column(db.String(20), nullable=False, default="worker")
    department = db.Column(db.String(30), default="")
    active = db.Column(db.Boolean, default=True)

class Shift(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    shift_date = db.Column(db.Date, nullable=False)
    hours = db.Column(db.String(10), nullable=False)
    user = db.relationship("User")
    __table_args__ = (db.UniqueConstraint("user_id", "shift_date", name="uq_user_shift_date"),)

class Equipment(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    code = db.Column(db.String(100), nullable=False)
    site = db.Column(db.String(30), nullable=False)
    filters_json = db.Column(db.Text, default="[]")
    @property
    def filters(self):
        try: return json.loads(self.filters_json or "[]")
        except Exception: return []

class Task(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(250), nullable=False)
    description = db.Column(db.Text, default="")
    equipment_id = db.Column(db.Integer, db.ForeignKey("equipment.id"), nullable=False)
    assigned_to = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=True)
    due_date = db.Column(db.Date, nullable=False, default=date.today)
    status = db.Column(db.String(30), default="new")
    created_by = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    before_photos = db.Column(db.Text, default="[]")
    after_photos = db.Column(db.Text, default="[]")
    worker_comment = db.Column(db.Text, default="")
    review_comment = db.Column(db.Text, default="")
    reviewed_by = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=True)
    reviewed_at = db.Column(db.DateTime, nullable=True)
    equipment = db.relationship("Equipment")
    assignee = db.relationship("User", foreign_keys=[assigned_to])
    creator = db.relationship("User", foreign_keys=[created_by])
    reviewer = db.relationship("User", foreign_keys=[reviewed_by])
    @property
    def before_list(self):
        try: return json.loads(self.before_photos or "[]")
        except Exception: return []
    @property
    def after_list(self):
        try: return json.loads(self.after_photos or "[]")
        except Exception: return []

def current_user():
    return db.session.get(User, session.get("user_id")) if session.get("user_id") else None

@app.context_processor
def inject_globals():
    return {"current_user": current_user, "ROLE_LABELS": ROLES}

def login_required(fn):
    @wraps(fn)
    def wrapped(*a, **kw):
        if not current_user():
            return redirect(url_for("login", next=request.path))
        return fn(*a, **kw)
    return wrapped

def roles_required(*roles):
    def deco(fn):
        @wraps(fn)
        def wrapped(*a, **kw):
            u = current_user()
            if not u: return redirect(url_for("login"))
            if u.role not in roles: abort(403)
            return fn(*a, **kw)
        return wrapped
    return deco

def save_photos(files):
    saved = []
    for f in files:
        if not f or not f.filename: continue
        ext = f.filename.rsplit(".", 1)[-1].lower() if "." in f.filename else ""
        if ext not in ALLOWED: continue
        name = f"{uuid.uuid4().hex}.{ext}"
        f.save(UPLOAD_DIR / name)
        saved.append({"filename": name, "uploaded_at": datetime.now().astimezone().isoformat(timespec="seconds")})
    return saved

@app.cli.command("init-db")
def init_db():
    db.create_all()
    click.echo("Таблицы базы данных созданы.")

@app.cli.command("create-admin")
@click.option("--name", prompt="ФИО администратора")
@click.option("--username", prompt="Логин")
@click.password_option()
def create_admin(name, username, password):
    db.create_all()
    if User.query.filter_by(username=username).first():
        raise click.ClickException("Такой логин уже существует")
    db.session.add(User(name=name, username=username, password_hash=generate_password_hash(password), role="admin"))
    db.session.commit()
    click.echo("Администратор создан.")

@app.cli.command("import-seed")
def import_seed():
    db.create_all()
    data = json.loads((ROOT / "seed_data.json").read_text(encoding="utf-8"))
    added_eq = 0
    for item in data["equipment"]:
        if not Equipment.query.filter_by(site=item["site"], code=item["code"]).first():
            db.session.add(Equipment(code=item["code"], site=item["site"], filters_json=json.dumps(item.get("filters", []), ensure_ascii=False)))
            added_eq += 1
    added_users = 0
    for e in data["employees"]:
        username = (re.sub(r"[^a-z0-9]+", ".", e["name"].lower().replace("ё","е").replace("а","a").replace("б","b").replace("в","v").replace("г","g").replace("д","d").replace("е","e").replace("ж","zh").replace("з","z").replace("и","i").replace("й","i").replace("к","k").replace("л","l").replace("м","m").replace("н","n").replace("о","o").replace("п","p").replace("р","r").replace("с","s").replace("т","t").replace("у","u").replace("ф","f").replace("х","h").replace("ц","ts").replace("ч","ch").replace("ш","sh").replace("щ","sch").replace("ы","y").replace("э","e").replace("ю","yu").replace("я","ya")).strip(".") + "." + e.get("department","").lower())
        person = User.query.filter_by(name=e["name"], department=e.get("department","")).first()
        if not person:
            # Imported roster entries are inactive until credentials are assigned by an administrator.
            person = User(name=e["name"], username=f"pending{added_users+1}", password_hash=generate_password_hash(uuid.uuid4().hex), role="worker", department=e.get("department",""), active=False)
            db.session.add(person); db.session.flush()
            added_users += 1
        for day, hours in e.get("shifts", {}).items():
            shift_day = date.fromisoformat(day)
            if not Shift.query.filter_by(user_id=person.id, shift_date=shift_day).first():
                db.session.add(Shift(user_id=person.id, shift_date=shift_day, hours=str(hours)))
    db.session.commit()
    click.echo(f"Добавлено установок: {added_eq}; импортировано карточек сотрудников: {added_users}; смены декабря 2026 загружены из исходного графика.")

@app.route("/")
@login_required
def dashboard():
    u = current_user()
    q = Task.query
    if u.role == "worker": q = q.filter_by(assigned_to=u.id)
    tasks = q.order_by(Task.due_date.desc(), Task.id.desc()).limit(100).all()
    today = date.today()
    on_duty = Shift.query.filter_by(shift_date=today).join(User).filter(User.active == True).order_by(User.department, User.name).all() if u.role != "worker" else []
    my_shifts = Shift.query.filter(Shift.user_id == u.id, Shift.shift_date >= today).order_by(Shift.shift_date).limit(14).all() if u.role == "worker" else []
    counts = {
        "new": q.filter_by(status="new").count(),
        "progress": q.filter_by(status="in_progress").count(),
        "review": q.filter_by(status="review").count(),
        "done": q.filter_by(status="done").count(),
    }
    return render_template("dashboard.html", tasks=tasks, counts=counts, sites=["ЦПС","УСТК-1","УСТК-2"], on_duty=on_duty, my_shifts=my_shifts, today=today)

@app.route("/login", methods=["GET","POST"])
def login():
    if request.method == "POST":
        u = User.query.filter_by(username=request.form.get("username",""), active=True).first()
        if u and check_password_hash(u.password_hash, request.form.get("password","")):
            session.clear(); session["user_id"] = u.id
            return redirect(request.args.get("next") or url_for("dashboard"))
        flash("Неверный логин или пароль, либо учётная запись не активирована.", "error")
    return render_template("login.html")

@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))

@app.route("/tasks/new", methods=["GET","POST"])
@roles_required("admin","engineer")
def new_task():
    equipment = Equipment.query.order_by(Equipment.site, Equipment.code).all()
    workers = User.query.filter_by(active=True, role="worker").order_by(User.name).all()
    if request.method == "POST":
        t = Task(title=request.form["title"].strip(), description=request.form.get("description",""),
                 equipment_id=int(request.form["equipment_id"]), assigned_to=int(request.form["assigned_to"]) if request.form.get("assigned_to") else None,
                 due_date=date.fromisoformat(request.form["due_date"]), created_by=current_user().id)
        db.session.add(t); db.session.commit()
        flash("Задание создано.", "success")
        return redirect(url_for("dashboard"))
    return render_template("new_task.html", equipment=equipment, workers=workers, today=date.today().isoformat())

@app.route("/tasks/<int:task_id>", methods=["GET","POST"])
@login_required
def task_detail(task_id):
    t = db.get_or_404(Task, task_id)
    u = current_user()
    if u.role == "worker" and t.assigned_to != u.id: abort(403)
    can_work = u.role in ("worker","engineer","admin") and t.status != "done"
    can_review = u.role in ("engineer","admin","manager") and t.status == "review"
    if request.method == "POST":
        action = request.form.get("action")
        if action == "before" and can_work:
            pics = save_photos(request.files.getlist("photos"))
            if pics:
                t.before_photos = json.dumps(t.before_list + pics)
                if t.status == "new": t.status = "in_progress"
                db.session.commit(); flash("Фото до начала работ загружены.", "success")
        elif action == "finish" and can_work:
            pics = save_photos(request.files.getlist("photos"))
            if pics: t.after_photos = json.dumps(t.after_list + pics)
            t.worker_comment = request.form.get("worker_comment","")
            if not t.before_list or not t.after_list:
                flash("Для отправки на проверку нужны фотографии до и после работ.", "error")
            else:
                t.status = "review"; db.session.commit()
                flash("Работа отправлена на проверку руководителю/инженеру.", "success")
        elif action == "review" and can_review:
            decision = request.form.get("decision")
            t.review_comment = request.form.get("review_comment","")
            if decision == "approve":
                t.status = "done"; t.reviewed_by = u.id; t.reviewed_at = datetime.utcnow()
            else:
                t.status = "in_progress"
            db.session.commit()
            flash("Результат проверки сохранён.", "success")
        return redirect(url_for("task_detail", task_id=t.id))
    return render_template("task.html", task=t, can_work=can_work, can_review=can_review)

@app.route("/uploads/<path:filename>")
@login_required
def uploaded_file(filename):
    # A photo must belong to a task visible to the current account.
    u = current_user()
    found = False
    for t in Task.query.all():
        names = [p.get("filename") if isinstance(p, dict) else p for p in (t.before_list + t.after_list)]
        if filename in names:
            if u.role != "worker" or t.assigned_to == u.id:
                found = True
            break
    if not found: abort(404)
    return send_from_directory(UPLOAD_DIR, filename)

@app.route("/equipment")
@login_required
def equipment_list():
    site = request.args.get("site","")
    q = Equipment.query
    if site: q = q.filter_by(site=site)
    return render_template("equipment.html", equipment=q.order_by(Equipment.site, Equipment.code).all(), sites=["ЦПС","УСТК-1","УСТК-2"], selected=site)

@app.route("/staff")
@roles_required("admin","engineer","manager")
def staff():
    users = User.query.order_by(User.department, User.name).all()
    return render_template("staff.html", users=users)

@app.route("/staff/<int:user_id>/edit", methods=["GET","POST"])
@roles_required("admin")
def staff_edit(user_id):
    person = db.get_or_404(User, user_id)
    if request.method == "POST":
        username = request.form["username"].strip()
        other = User.query.filter(User.username == username, User.id != person.id).first()
        if other:
            flash("Такой логин уже используется.", "error")
        else:
            person.username = username
            person.name = request.form["name"].strip()
            person.department = request.form.get("department", "")
            person.role = request.form["role"]
            person.active = request.form.get("active") == "on"
            if request.form.get("password"):
                person.password_hash = generate_password_hash(request.form["password"])
            db.session.commit(); flash("Учётная запись обновлена.", "success")
            return redirect(url_for("staff"))
    return render_template("staff_edit.html", person=person, roles=ROLES)

@app.route("/staff/new", methods=["GET","POST"])
@roles_required("admin")
def staff_new():
    if request.method == "POST":
        username = request.form["username"].strip()
        if User.query.filter_by(username=username).first():
            flash("Логин уже занят.", "error")
        else:
            db.session.add(User(name=request.form["name"].strip(), username=username, password_hash=generate_password_hash(request.form["password"]), role=request.form["role"], department=request.form.get("department",""), active=True))
            db.session.commit(); flash("Сотрудник добавлен.", "success")
            return redirect(url_for("staff"))
    return render_template("staff_new.html", roles=ROLES)

@app.errorhandler(403)
def forbidden(e): return render_template("message.html", title="Нет доступа", message="У вашей учётной записи нет прав для этого раздела."), 403

@app.errorhandler(413)
def too_large(e): return render_template("message.html", title="Файл слишком большой", message="Максимальный размер запроса — 20 МБ. Уменьшите размер фотографий."), 413

with app.app_context():
    db.create_all()
