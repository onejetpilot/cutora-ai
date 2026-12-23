"""Long-polling Telegram bot sharing the studio's local project store."""
import json
import os
import tempfile
import time
from urllib.parse import urlsplit
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from fastapi import HTTPException

from .service import MAX_BYTES, ROOT, TOKEN, db, ingest
from . import wallet


BOT_LIMIT = min(MAX_BYTES, 20_000_000)
APP_URL = os.environ.get("CUTORA_APP_URL", "").rstrip("/")
GATEWAY = "https://api.telegram.org"


def call(method, **data):
    request = Request(f"{GATEWAY}/bot{TOKEN}/{method}",
                      data=json.dumps(data).encode(), headers={"Content-Type": "application/json"})
    with urlopen(request, timeout=35) as response:
        payload = json.load(response)
    if not payload.get("ok"):
        raise RuntimeError("Telegram API returned an error")
    return payload["result"]


def send(owner, text, page="home", label="Открыть студию"):
    return call("sendMessage", chat_id=owner, text=text, reply_markup={"inline_keyboard":[[
        {"text": label, "web_app": {"url": f"{APP_URL}/#{page}"}}
    ]]})


def handle(update):
    checkout = update.get("pre_checkout_query")
    if checkout:
        with db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            valid = wallet.claim_checkout(conn, checkout["from"]["id"], checkout)
        params = {"error_message": "Счёт не доступен. Откройте новый счёт в профиле."} if not valid else {}
        call("answerPreCheckoutQuery", pre_checkout_query_id=checkout["id"], ok=valid, **params)
        return
    message = update.get("message", {})
    chat = message.get("chat", {})
    if chat.get("type") != "private" or chat.get("id") != message.get("from", {}).get("id"):
        return
    owner = chat["id"]
    if payment := message.get("successful_payment"):
        with db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            credited = wallet.record_payment(conn, owner, payment)
        if credited:
            send(owner, "Кредиты зачислены. Баланс доступен в профиле.", "profile", "Открыть профиль")
        return
    text = message.get("text", "").split(maxsplit=1)
    command = text[0].split("@", 1)[0] if text else ""
    if command in ("/support", "/paysupport"):
        contact = os.environ.get("CUTORA_SUPPORT", "")
        send(owner, f"Поддержка Cutora AI: {contact}" if contact else
             "Контакт поддержки пока не задан.", "profile", "Открыть профиль")
        return
    if command in ("/balance", "/settings"):
        send(owner, "Баланс и настройки доступны в студии.", "profile", "Открыть профиль")
        return
    if command in ("/start", "/help", "/app", "/edit", "/projects"):
        page = {"/projects": "projects", "/edit": "studio"}.get(command, "home")
        send(owner, "Cutora AI сокращает паузы, оформляет субтитры и экспортирует MP4. Пришлите видео или загрузите его в студии.", page)
        return
    media = message.get("video") or message.get("document")
    if not media:
        send(owner, "Пришлите видео с аудиодорожкой или выберите файл в студии.", "studio")
        return
    if media.get("file_size", 0) > BOT_LIMIT:
        send(owner, "Этот файл слишком большой для загрузки в чат. Загрузите его в студии.", "studio")
        return
    key = f"telegram:{update['update_id']}"
    with db() as conn:
        existing = conn.execute("SELECT id,status FROM projects WHERE owner=? AND source_key=?",
                                (owner, key)).fetchone()
    if existing:
        return
    try:
        remote = call("getFile", file_id=media["file_id"])["file_path"]
        with urlopen(f"{GATEWAY}/file/bot{TOKEN}/{remote}", timeout=35) as source:
            with tempfile.TemporaryFile(dir=ROOT) as spool:
                remaining = BOT_LIMIT
                while chunk := source.read(min(1024 * 1024, remaining + 1)):
                    remaining -= len(chunk)
                    if remaining < 0:
                        raise HTTPException(413, "Файл превышает лимит загрузки через чат")
                    spool.write(chunk)
                spool.seek(0)
                project = ingest(owner, media.get("file_name") or "Видео из Telegram", spool, key)
    except HTTPException as error:
        send(owner, str(error.detail), "studio")
        return
    send(owner, "Видео загружено. Выберите нарезку, формат и субтитры в студии.",
         "project/" + project["id"], "Настроить монтаж")


def notify():
    with db() as conn:
        items = conn.execute("SELECT id,owner,status,settings FROM projects WHERE owner>0 "
                             "AND notified=0 AND status IN ('COMPLETED','FAILED') LIMIT 20").fetchall()
    for row in items:
        # Reserve delivery of this terminal state. Telegram supplies no idempotent send key.
        with db() as conn:
            claim = conn.execute("UPDATE projects SET notified=1 WHERE id=? AND status=? AND notified=0",
                                 (row["id"], row["status"]))
            if not claim.rowcount:
                continue
        try:
            completed = row["status"] == "COMPLETED"
            send(row["owner"], "Ваш ролик готов." if completed else "Монтаж завершился ошибкой.",
                 "project/" + row["id"], "Открыть результат" if completed else "Открыть проект")
        except (OSError, RuntimeError, ValueError):
            print("Telegram: уведомление не подтверждено. Результат доступен в проектах.", flush=True)


def main():
    if not TOKEN or urlsplit(APP_URL).scheme != "https" or not urlsplit(APP_URL).hostname:
        raise SystemExit("Укажите TELEGRAM_BOT_TOKEN и HTTPS-адрес CUTORA_APP_URL")
    if not (ROOT / "cutora.sqlite3").is_file():
        raise SystemExit("Сначала запустите сервис Cutora AI")
    call("setMyCommands", commands=[
        {"command": "start", "description": "Открыть Cutora AI"},
        {"command": "edit", "description": "Начать монтаж"},
        {"command": "projects", "description": "Мои проекты"},
        {"command": "help", "description": "Как загрузить видео"},
        {"command": "balance", "description": "Баланс кредитов"},
        {"command": "support", "description": "Связаться с поддержкой"},
        {"command": "paysupport", "description": "Помощь с оплатой"},
        {"command": "settings", "description": "Открыть профиль"},
    ])
    offset = 0
    while True:
        try:
            notify()
            for update in call("getUpdates", offset=offset, timeout=4, allowed_updates=["message", "pre_checkout_query"]):
                try:
                    handle(update)
                except HTTPError as error:
                    if error.code not in (400, 403, 404):
                        raise
                    print(f"Telegram отклонил действие ({error.code}).", flush=True)
                offset = update["update_id"] + 1
        except (OSError, RuntimeError, ValueError):
            print("Telegram: запрос не завершился, повтор через 5 секунд.", flush=True)
            time.sleep(5)


if __name__ == "__main__":
    main()
