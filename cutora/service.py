from contextlib import asynccontextmanager, closing, contextmanager
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import sqlite3
import threading
import time
from urllib.parse import parse_qsl
from uuid import uuid4

from fastapi import Depends, FastAPI, File, Header, HTTPException, Query, Request, Response, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from typing import Literal

from .engine import EditError, analyze, cover, probe, render
from .subtitles import STYLES
from . import wallet


ROOT = Path(os.environ.get("CUTORA_DATA", "data")).resolve()
TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
LOCAL_KEY = os.environ.get("CUTORA_LOCAL_KEY", "")
MAX_BYTES = int(os.environ.get("CUTORA_MAX_BYTES", 100 * 1024 * 1024))
RETENTION = int(os.environ.get("CUTORA_RETENTION_DAYS", "30")) * 86400
ACTIVE = ("VALIDATING", "PREPROCESSING", "TRANSCRIBING", "ANALYZING", "RENDERING", "VALIDATING_RESULT")
STATIC = Path(__file__).with_name("static")
ADMIN_IDS = {int(value) for value in os.environ.get("CUTORA_ADMIN_IDS", "").split(",") if value}
stop = threading.Event()


@contextmanager
def db():
    with closing(sqlite3.connect(ROOT / "cutora.sqlite3", timeout=15)) as conn:
        conn.row_factory = sqlite3.Row
        with conn:
            yield conn


def init():
    ROOT.mkdir(parents=True, exist_ok=True)
    with db() as conn:
        conn.executescript("""
        PRAGMA journal_mode=WAL;
        CREATE TABLE IF NOT EXISTS sessions(token TEXT PRIMARY KEY, owner INTEGER, expires INTEGER);
        CREATE TABLE IF NOT EXISTS projects(
            id TEXT PRIMARY KEY, owner INTEGER, name TEXT, status TEXT, created INTEGER,
            settings TEXT, draft TEXT, result TEXT, error TEXT, notified INTEGER DEFAULT 0,
            duration REAL NOT NULL, source_key TEXT, attempts INTEGER NOT NULL DEFAULT 0,
            expires INTEGER NOT NULL, purged INTEGER NOT NULL DEFAULT 0, UNIQUE(owner, source_key)
        );
        CREATE TABLE IF NOT EXISTS render_requests(
            project TEXT NOT NULL, key TEXT NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(project,key)
        );
        """)
        conn.executescript(wallet.SCHEMA)
        conn.execute("BEGIN IMMEDIATE")
        interrupted = conn.execute("SELECT id,attempts FROM projects WHERE status IN (?,?,?,?,?,?)", ACTIVE).fetchall()
        for row in interrupted:
            if row["attempts"] < 3:
                conn.execute("UPDATE projects SET status='QUEUED' WHERE id=?", (row["id"],))
            else:
                wallet.finalize(conn, row["id"], False)
                conn.execute("UPDATE projects SET status='FAILED',notified=0,error=? WHERE id=?",
                             ("Обработка прервалась три раза.", row["id"]))


def telegram_owner(raw, token, now=None):
    pairs = parse_qsl(raw, keep_blank_values=True, strict_parsing=True, max_num_fields=32)
    fields = dict(pairs)
    signature = fields.pop("hash", "")
    if not token or len(fields) != len(pairs) - 1:
        raise ValueError("Некорректный initData")
    message = "\n".join(f"{key}={value}" for key, value in sorted(fields.items()))
    secret = hmac.digest(b"WebAppData", token.encode(), "sha256")
    expected = hmac.new(secret, message.encode(), hashlib.sha256).hexdigest()
    age = (time.time() if now is None else now) - int(fields["auth_date"])
    if not hmac.compare_digest(signature, expected) or not -30 <= age <= 3600:
        raise ValueError("Подпись или срок действия initData")
    owner = json.loads(fields["user"])["id"]
    if type(owner) is not int or owner <= 0:
        raise ValueError("Некорректный Telegram ID")
    return owner


def identity(request: Request):
    token = request.cookies.get("cutora_session", "")
    with db() as conn:
        row = conn.execute("SELECT owner FROM sessions WHERE token=? AND expires>?",
                           (token, time.time())).fetchone()
    if row is None:
        raise HTTPException(401, "Войдите через Telegram")
    return row["owner"]


def owned(conn, pid, owner):
    row = conn.execute("SELECT * FROM projects WHERE id=? AND owner=? AND status!='DELETED'",
                       (pid, owner)).fetchone()
    if row is None:
        raise HTTPException(404, "Проект не найден")
    return row


def view(row):
    output = {key: row[key] for key in ("id", "name", "status", "created", "duration", "error")}
    output["settings"] = json.loads(row["settings"]) if row["settings"] else None
    output["has_plan"] = bool(row["draft"])
    output["has_result"] = bool(row["result"])
    output["result_version"] = Path(row["result"]).stem if row["result"] else None
    return output


class Settings(BaseModel):
    cut_mode: Literal["smart", "light", "none"] = "smart"
    ratio: Literal["original", "9:16", "16:9", "1:1", "4:5"] = "9:16"
    style: Literal["glass", "karaoke", "punch", "minimal", "bold", "cinematic"] = "glass"
    language: Literal["auto", "ru", "en"] = "auto"
    accent: str | None = Field(None, pattern=r"^#[a-fA-F0-9]{6}$")
    font_size: int | None = Field(None, ge=16, le=160)
    subtitles: bool = True
    enhance_audio: bool = False
    max_credits: int | None = Field(None, ge=0)


def stage(pid, status):
    with db() as conn:
        conn.execute("UPDATE projects SET status=? WHERE id=?", (status, pid))


def purge():
    with db() as conn:
        conn.execute("UPDATE projects SET status='DELETED',draft=NULL,result=NULL,settings=NULL,name='',error=NULL "
                     "WHERE expires<=? AND status IN ('UPLOADED','COMPLETED','FAILED')", (time.time(),))
        ids = conn.execute("SELECT id FROM projects WHERE status='DELETED' AND purged=0 LIMIT 25").fetchall()
        conn.execute("DELETE FROM render_requests WHERE project IN (SELECT id FROM projects WHERE status='DELETED')")
    for row in ids:
        try:
            shutil.rmtree(ROOT / row["id"])
        except FileNotFoundError:
            pass
        except OSError:
            continue
        with db() as conn:
            conn.execute("UPDATE projects SET purged=1 WHERE id=?", (row["id"],))


def worker():
    cleanup_at = 0
    while not stop.is_set():
        if time.monotonic() >= cleanup_at:
            purge()
            cleanup_at = time.monotonic() + 30
        with db() as conn:
            row = conn.execute("""
                UPDATE projects SET status='VALIDATING',attempts=attempts+1
                WHERE id=(SELECT id FROM projects WHERE status='QUEUED' ORDER BY created LIMIT 1)
                RETURNING *
                """).fetchone()
        if row is None:
            stop.wait(.5)
            continue
        pid = row["id"]
        directory = ROOT / pid
        options = json.loads(row["settings"])
        previous = json.loads(row["draft"]) if row["draft"] else None
        result = f"{uuid4().hex}.mp4"
        try:
            with db() as conn:
                reservation = conn.execute("SELECT trial FROM reservations WHERE project=?", (pid,)).fetchone()
            if previous and previous["analysis_options"] == [options["language"], options["cut_mode"]]:
                draft = previous
            else:
                draft = analyze(directory / "source", None if options["language"] == "auto" else options["language"],
                                os.environ.get("CUTORA_MODEL", "base"), options["cut_mode"],
                                progress=lambda status: stage(pid, status))
                draft["analysis_options"] = [options["language"], options["cut_mode"]]
                with db() as conn:
                    conn.execute("UPDATE projects SET draft=? WHERE id=?", (json.dumps(draft), pid))
            render(directory / "source", directory / result, draft, style=options["style"],
                   ratio=options["ratio"], subtitles=options["subtitles"], accent=options["accent"],
                   font_size=options["font_size"], watermark=bool(reservation and reservation["trial"]),
                   enhance_audio=options.get("enhance_audio", False),
                   progress=lambda status: stage(pid, status))
            with db() as conn:
                conn.execute("BEGIN IMMEDIATE")
                wallet.finalize(conn, pid, True)
                conn.execute("UPDATE projects SET status='COMPLETED',result=?,notified=0,expires=? WHERE id=?",
                             (result, int(time.time()) + RETENTION, pid))
        except Exception as error:
            if row["attempts"] < 3 and (isinstance(error, OSError) or (
                isinstance(error, EditError) and error.__cause__ is not None
            )):
                stage(pid, "QUEUED")
                stop.wait(row["attempts"])
                continue
            with db() as conn:
                conn.execute("BEGIN IMMEDIATE")
                wallet.finalize(conn, pid, False)
                conn.execute("UPDATE projects SET status='FAILED',error=?,notified=0 WHERE id=?",
                             ("Обработка не завершилась. Проверьте исходник и доступность FFmpeg и модели Whisper.", pid))


@asynccontextmanager
async def lifespan(app):
    init()
    stop.clear()
    thread = threading.Thread(target=worker, daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join(timeout=4)


app = FastAPI(title="Cutora AI", lifespan=lifespan)
app.mount("/assets", StaticFiles(directory=STATIC), name="assets")


@app.middleware("http")
async def enforce_upload_size(request: Request, call_next):
    if request.method == "POST" and request.url.path.rstrip("/") == "/api/projects":
        size = request.headers.get("content-length", "")
        if not size.isdecimal():
            return JSONResponse({"detail": "Укажите размер запроса"}, 411)
        if int(size) > MAX_BYTES + 64 * 1024:
            return JSONResponse({"detail": "Файл превышает лимит загрузки"}, 413)
    return await call_next(request)


@app.get("/")
def home():
    return FileResponse(STATIC / "index.html")


@app.post("/api/auth/telegram")
async def auth(request: Request, response: Response):
    body = await request.json()
    if not isinstance(body, dict):
        raise HTTPException(400, "Ожидается объект JSON")
    try:
        if (LOCAL_KEY and request.url.hostname in ("localhost", "127.0.0.1", "::1")
                and isinstance(body.get("local_key"), str) and hmac.compare_digest(
            body["local_key"].encode(), LOCAL_KEY.encode()
        )):
            owner = 0
        else:
            owner = telegram_owner(body.get("init_data", ""), TOKEN)
    except (ValueError, TypeError, AttributeError, KeyError):
        raise HTTPException(401, "Не удалось подтвердить вход")
    session = secrets.token_urlsafe(32)
    with db() as conn:
        conn.execute("DELETE FROM sessions WHERE expires<=?", (time.time(),))
        conn.execute("INSERT INTO sessions VALUES(?,?,?)", (session, owner, int(time.time()) + 86400))
    response.set_cookie("cutora_session", session, httponly=True, samesite="strict",
                        secure=owner != 0, max_age=86400)
    return {"owner": owner}


@app.get("/api/users/me")
def me(owner: int = Depends(identity)):
    return {"owner": owner, "admin": owner > 0 and owner in ADMIN_IDS}


def ingest(owner, name, stream, source_key=None):
    pid = uuid4().hex
    directory = ROOT / pid
    directory.mkdir()
    try:
        with (directory / "source").open("wb") as target:
            remaining = MAX_BYTES
            while chunk := stream.read(min(1024 * 1024, remaining + 1)):
                remaining -= len(chunk)
                if remaining < 0:
                    raise HTTPException(413, "Файл превышает лимит загрузки")
                target.write(chunk)
        try:
            video, _, duration = probe(directory / "source")
        except (EditError, ValueError):
            raise HTTPException(422, "Не удалось прочитать видео с аудиодорожкой")
        if not 5 <= duration <= 300 or video["width"] * video["height"] > 4096 * 2160:
            raise HTTPException(422, "Поддерживаются ролики 5–300 секунд, до 4096×2160 по площади")
        with db() as conn:
            created = int(time.time())
            conn.execute("INSERT INTO projects(id,owner,name,status,created,duration,source_key,expires) "
                         "VALUES(?,?,?,?,?,?,?,?)",
                         (pid, owner, Path(name).name[:100], "UPLOADED", created, duration, source_key, created + RETENTION))
            return view(owned(conn, pid, owner))
    except sqlite3.IntegrityError:
        shutil.rmtree(directory)
        with db() as conn:
            row = conn.execute("SELECT * FROM projects WHERE owner=? AND source_key=?",
                               (owner, source_key)).fetchone()
        if row and row["status"] != "DELETED":
            return view(row)
        raise HTTPException(409, "Этот файл был удалён")
    except Exception:
        shutil.rmtree(directory)
        raise


@app.post("/api/projects", status_code=201)
def upload(file: UploadFile = File(), owner: int = Depends(identity)):
    return ingest(owner, file.filename or "Видео", file.file)


@app.get("/api/projects")
def projects(owner: int = Depends(identity)):
    with db() as conn:
        return [view(row) for row in conn.execute(
            "SELECT * FROM projects WHERE owner=? AND status!='DELETED' ORDER BY created DESC", (owner,))]


@app.get("/api/projects/{pid}")
def project(pid: str, owner: int = Depends(identity)):
    with db() as conn:
        return view(owned(conn, pid, owner))


IDLE = ("UPLOADED", "COMPLETED", "FAILED")


@app.post("/api/projects/{pid}/render", status_code=202)
def enqueue(pid: str, settings: Settings, owner: int = Depends(identity),
            key: str | None = Header(None, alias="Idempotency-Key", min_length=16, max_length=64)):
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = owned(conn, pid, owner)
        raw = settings.model_dump_json(exclude={"max_credits"})
        if key:
            duplicate = conn.execute("SELECT payload FROM render_requests WHERE project=? AND key=?",
                                     (pid, key)).fetchone()
            if duplicate:
                if not hmac.compare_digest(duplicate["payload"], raw):
                    raise HTTPException(409, "Этот запрос уже использован для других параметров")
                return view(row)
        if row["status"] not in IDLE:
            raise HTTPException(409, "Проект уже обрабатывается")
        running = conn.execute("SELECT count(*) FROM projects WHERE owner=? AND "
                               "status NOT IN ('DELETED','UPLOADED','COMPLETED','FAILED')", (owner,)).fetchone()[0]
        if running >= 2:
            raise HTTPException(429, "У вас уже два задания в работе")
        order = wallet.quote(conn, owner, row["duration"], settings.ratio, settings.style)
        if settings.max_credits is not None and order["credits"] > settings.max_credits:
            raise HTTPException(409, "Стоимость изменилась. Обновите расчёт и подтвердите экспорт.")
        wallet.reserve(conn, owner, pid, order)
        if key:
            conn.execute("INSERT INTO render_requests VALUES(?,?,?)", (pid, key, raw))
        query = conn.execute("UPDATE projects SET status='QUEUED',settings=?,error=NULL,attempts=0 "
                             "WHERE id=? AND owner=? AND status IN ('UPLOADED','COMPLETED','FAILED')",
                             (raw, pid, owner))
        if query.rowcount != 1:
            owned(conn, pid, owner)
            raise HTTPException(409, "Проект уже обрабатывается")
        return view(owned(conn, pid, owner))


@app.get("/api/projects/{pid}/transcript")
def transcript(pid: str, owner: int = Depends(identity)):
    with db() as conn:
        row = owned(conn, pid, owner)
        if not row["draft"]:
            raise HTTPException(409, "Монтажный план ещё не готов")
        return json.loads(row["draft"])


class Revision(BaseModel):
    words: list[str] = Field(max_length=10000)
    restored: list[int] = Field(max_length=10000)


@app.patch("/api/projects/{pid}/transcript")
def revise(pid: str, changes: Revision, owner: int = Depends(identity)):
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = owned(conn, pid, owner)
        if row["status"] not in IDLE or not row["draft"]:
            raise HTTPException(409, "Монтажный план недоступен для редактирования")
        draft = json.loads(row["draft"])
        if (len(changes.words) != len(draft["words"])
                or any(len(word) > 100 or not word.strip() for word in changes.words)
                or any(not 0 <= index < len(draft["cuts"]) for index in changes.restored)):
            raise HTTPException(422, "Исправьте текст или список интервалов")
        for word, replacement in zip(draft["words"], changes.words):
            word["text"] = replacement.strip()
        restored = set(changes.restored)
        for index, cut in enumerate(draft["cuts"]):
            cut["restored"] = index in restored
        conn.execute("UPDATE projects SET draft=? WHERE id=?", (json.dumps(draft), pid))
        return draft


@app.get("/api/projects/{pid}/video")
def video(pid: str, download: bool = False, owner: int = Depends(identity)):
    with db() as conn:
        row = owned(conn, pid, owner)
        if not row["result"]:
            raise HTTPException(404, "Экспорт ещё не готов")
        return FileResponse(ROOT / pid / row["result"], media_type="video/mp4",
                            headers={"Cache-Control": "private, no-store"},
                            filename="Cutora.mp4" if download else None)


@app.get("/api/projects/{pid}/cover")
def project_cover(pid: str, at: float = Query(ge=0, le=300), owner: int = Depends(identity)):
    with db() as conn:
        row = owned(conn, pid, owner)
        if not row["result"]:
            raise HTTPException(404, "Сначала экспортируйте ролик")
        path = ROOT / pid / row["result"]
    try:
        content = cover(path, at)
    except ValueError as error:
        raise HTTPException(422, str(error))
    except (EditError, OSError):
        raise HTTPException(422, "Кадр недоступен")
    return Response(content, media_type="image/png",
                    headers={"Content-Disposition": 'attachment; filename="Cutora-cover.png"',
                             "Cache-Control": "private, no-store"})


@app.delete("/api/projects/{pid}", status_code=204)
def delete(pid: str, owner: int = Depends(identity)):
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = owned(conn, pid, owner)
        if row["status"] not in IDLE:
            raise HTTPException(409, "Дождитесь окончания обработки")
        conn.execute("UPDATE projects SET status='DELETED',draft=NULL,result=NULL,settings=NULL,name='',error=NULL "
                     "WHERE id=?", (pid,))
        conn.execute("DELETE FROM render_requests WHERE project=?", (pid,))
    purge()


@app.get("/api/styles")
def styles():
    return STYLES


@app.post("/api/projects/{pid}/quote")
def price(pid: str, settings: Settings, owner: int = Depends(identity)):
    with db() as conn:
        row = owned(conn, pid, owner)
        return wallet.quote(conn, owner, row["duration"], settings.ratio, settings.style)


@app.get("/api/wallet/balance")
def credits(owner: int = Depends(identity)):
    with db() as conn:
        operations = conn.execute("SELECT credits,operation,created FROM ledger WHERE owner=? "
                                  "ORDER BY created DESC LIMIT 30", (owner,)).fetchall()
        enabled = bool(wallet.STARS and owner > 0 and TOKEN)
        return {"enabled": enabled, "available": wallet.available(conn, owner),
                "trial": enabled and wallet.trial_available(conn, owner), "stars": wallet.STARS,
                "pack": wallet.CREDITS, "operations": [dict(row) for row in operations]}


@app.post("/api/payments/invoice")
def invoice(owner: int = Depends(identity)):
    if not wallet.STARS or owner <= 0 or not TOKEN:
        raise HTTPException(404, "Пополнение сейчас недоступно")
    from .bot import call

    with db() as conn:
        payload = wallet.create_invoice(conn, owner)
    try:
        url = call("createInvoiceLink", title="Кредиты Cutora AI", currency="XTR",
                   provider_token="", payload=payload, description=f"{wallet.CREDITS} кредитов на монтаж",
                   prices=[{"label": "Кредиты", "amount": wallet.STARS}])
    except (OSError, RuntimeError, ValueError):
        raise HTTPException(502, "Telegram не создал счёт. Попробуйте ещё раз.")
    return {"url": url}


@app.get("/api/admin/overview")
def admin(owner: int = Depends(identity)):
    if owner not in ADMIN_IDS or owner <= 0:
        raise HTTPException(404, "Раздел недоступен")
    with db() as conn:
        counts = conn.execute("SELECT status,count(*) FROM projects WHERE status!='DELETED' GROUP BY status")
        users = conn.execute("SELECT count(DISTINCT owner) FROM projects WHERE owner>0").fetchone()[0]
        sales = conn.execute("SELECT coalesce(sum(stars),0) FROM invoices WHERE charge IS NOT NULL").fetchone()[0]
        return {"projects": dict(counts), "users": users, "paid_stars": sales}
