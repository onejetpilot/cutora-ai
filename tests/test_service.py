import hashlib
import hmac
import io
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

from fastapi.testclient import TestClient

from cutora import bot, service, wallet
from cutora.engine import probe


TOKEN = "test-auth-only"


def signed(owner, when=None):
    fields = {"auth_date": str(int(time.time() if when is None else when)),
              "user": json.dumps({"id": owner}, separators=(",", ":"))}
    secret = hmac.digest(b"WebAppData", TOKEN.encode(), "sha256")
    data = "\n".join(f"{name}={value}" for name, value in sorted(fields.items()))
    fields["hash"] = hmac.new(secret, data.encode(), hashlib.sha256).hexdigest()
    return urlencode(fields)


class ServiceTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.enterContext(patch.object(service, "ROOT", Path(directory.name)))
        self.enterContext(patch.object(service, "TOKEN", TOKEN))
        self.enterContext(patch.object(service, "ADMIN_IDS", {12}))
        self.enterContext(patch.object(wallet, "STARS", 15))
        self.client = self.enterContext(TestClient(service.app, base_url="https://testserver"))

    def login(self, owner):
        result = self.client.post("/api/auth/telegram", json={"init_data": signed(owner)})
        self.assertEqual(result.status_code, 200, result.text)

    def test_auth_ownership_admin_and_deletion(self):
        self.assertEqual(self.client.get("/api/projects").status_code, 401)
        for invalid in (signed(12, time.time() - 4000), signed(12) + "&auth_date=2", signed(12)[:-1]):
            self.assertEqual(self.client.post("/api/auth/telegram", json={"init_data": invalid}).status_code, 401)
        self.login(12)
        self.assertEqual(self.client.get("/api/admin/overview").status_code, 200)
        with patch.object(service, "probe", return_value=({"width": 320, "height": 240}, {}, 6)):
            item = self.client.post("/api/projects", files={"file": ("fixture.mp4", b"container")})
            self.assertEqual(item.status_code, 201, item.text)
        pid = item.json()["id"]
        self.login(13)
        self.assertEqual(self.client.get("/api/admin/overview").status_code, 404)
        self.assertEqual(self.client.get(f"/api/projects/{pid}").status_code, 404)
        self.assertEqual(self.client.get(f"/api/projects/{pid}/video").status_code, 404)
        self.assertEqual(self.client.get(f"/api/projects/{pid}/cover?at=1").status_code, 404)
        self.assertEqual(self.client.delete(f"/api/projects/{pid}").status_code, 404)
        self.login(12)
        deletion = self.client.delete(f"/api/projects/{pid}")
        self.assertEqual(deletion.status_code, 204, deletion.text)
        self.assertFalse((service.ROOT / pid).exists())
        self.assertEqual(self.client.get("/api/projects").json(), [])

    def test_charge_deduplication_and_failed_reservation_release(self):
        with service.db() as conn:
            key = wallet.create_invoice(conn, 12)
            payment = {"invoice_payload": key, "total_amount": 15, "currency": "XTR",
                       "telegram_payment_charge_id": "charge-unique"}
            self.assertFalse(wallet.can_checkout(conn, 99, payment))
            self.assertFalse(wallet.can_checkout(conn, 12, {**payment, "total_amount": 14}))
            self.assertTrue(wallet.can_checkout(conn, 12, payment))
            self.assertTrue(wallet.claim_checkout(conn, 12, {**payment, "id":"checkout-1"}))
            self.assertTrue(wallet.claim_checkout(conn, 12, {**payment, "id":"checkout-1"}))
            self.assertFalse(wallet.claim_checkout(conn, 12, {**payment, "id":"checkout-2"}))
            self.assertTrue(wallet.record_payment(conn, 12, payment))
            second = wallet.create_invoice(conn, 12)
            self.assertFalse(wallet.record_payment(conn, 12, {**payment, "invoice_payload": second}))
            self.assertFalse(wallet.record_payment(conn, 12, payment))
            self.assertFalse(wallet.can_checkout(conn, 12, payment))
            initial = wallet.available(conn, 12)
            self.assertEqual(initial, wallet.CREDITS)
            wallet.reserve(conn, 12, "p1", wallet.quote(conn, 12, 6, "9:16", "glass"))
            self.assertFalse(wallet.trial_available(conn, 12))
            wallet.finalize(conn, "p1", False)
            self.assertTrue(wallet.trial_available(conn, 12))
            wallet.reserve(conn, 12, "p2", wallet.quote(conn, 12, 6, "9:16", "glass"))
            wallet.finalize(conn, "p2", True)
            self.assertFalse(wallet.trial_available(conn, 12))
            wallet.reserve(conn, 12, "p3", wallet.quote(conn, 12, 6, "9:16", "glass"))
            self.assertEqual(wallet.available(conn, 12), initial - 2)
            wallet.finalize(conn, "p3", False)
            self.assertEqual(wallet.available(conn, 12), initial)
            wallet.reserve(conn, 12, "p4", wallet.quote(conn, 12, 6, "9:16", "glass"))
            wallet.finalize(conn, "p4", True)
            wallet.finalize(conn, "p4", True)
            self.assertEqual(wallet.available(conn, 12), initial - 2)

    def test_bot_reuses_project_for_replayed_upload(self):
        update = {"update_id":11, "message":{"chat":{"id":12,"type":"private"}, "from":{"id":12},
                   "video":{"file_id":"video-id","file_name":"clip.mp4","file_size":4}}}
        with (patch.object(bot, "call", return_value={"file_path":"videos/file.mp4"}) as call,
              patch.object(bot, "urlopen", return_value=io.BytesIO(b"file")),
              patch.object(bot, "send") as send,
              patch.object(service, "probe", return_value=({"width":320, "height":240}, {}, 6))):
            bot.handle(update)
            bot.handle(update)
        self.assertEqual(call.call_count, 1)
        self.assertEqual(send.call_count, 1)
        self.login(12)
        self.assertEqual(len(self.client.get("/api/projects").json()), 1)

    @unittest.skipUnless(os.environ.get("CUTORA_E2E_FIXTURES"), "Нужны синтетические видео, см. README")
    def test_real_worker_export_revision_and_trial(self):
        source = Path(os.environ["CUTORA_E2E_FIXTURES"]) / "en.mp4"
        self.login(12)
        with source.open("rb") as video:
            item = self.client.post("/api/projects", files={"file": ("en.mp4", video)})
        self.assertEqual(item.status_code, 201, item.text)
        path = "/api/projects/" + item.json()["id"]

        def complete(params, key):
            queued = self.client.post(path + "/render", json=params, headers={"Idempotency-Key": key})
            self.assertEqual(queued.status_code, 202, queued.text)
            deadline = time.monotonic() + 75
            while time.monotonic() < deadline:
                state = self.client.get(path).json()
                if state["status"] in ("COMPLETED", "FAILED"):
                    self.assertEqual(state["status"], "COMPLETED", state)
                    break
                time.sleep(.25)
            else:
                self.fail("Монтаж не завершился")
            result = self.client.get(path + "/video", headers={"Range": "bytes=0-31"})
            self.assertEqual(result.status_code, 206)
            self.assertIn(b"ftyp", result.content)
            return state["result_version"], probe(service.ROOT / item.json()["id"] /
                                                   (state["result_version"] + ".mp4"))[2]

        params = {"language":"en", "style":"glass", "ratio":"original"}
        self.assertTrue(self.client.post(path + "/quote", json=params).json()["trial"])
        first, length = complete({**params, "max_credits": 0}, "test-first-export")
        self.assertFalse(self.client.get("/api/wallet/balance").json()["trial"])
        draft = self.client.get(path + "/transcript").json()
        self.assertTrue(draft["words"])
        self.assertTrue(draft["cuts"])
        words = [word["text"] for word in draft["words"]]
        words[0] = "Corrected"
        changes = self.client.patch(path + "/transcript", json={"words":words, "restored":[0]})
        self.assertEqual(changes.status_code, 200)
        self.assertTrue(changes.json()["cuts"][0]["restored"])
        with service.db() as conn:
            conn.execute("INSERT INTO ledger VALUES('test-grant',12,10,'purchase',0)")
        conflict = self.client.post(path + "/render", json={**params, "max_credits": 0},
                                    headers={"Idempotency-Key": "test-denied-reprice"})
        self.assertEqual(conflict.status_code, 409)
        with patch.object(service, "analyze", side_effect=AssertionError("ASR must be reused")):
            second, restored_length = complete({**params, "style":"bold"}, "test-second-export")
        self.assertNotEqual(first, second)
        self.assertGreater(restored_length, length + 1)
        cover = self.client.get(path + "/cover?at=1.1")
        self.assertEqual(cover.status_code, 200, cover.text if cover.status_code != 200 else "")
        self.assertTrue(cover.content.startswith(b"\x89PNG\r\n\x1a\n"))
        self.assertEqual(self.client.get(path + "/cover?at=25").status_code, 422)
        replay = self.client.post(path + "/render", json={**params, "style":"bold"},
                                  headers={"Idempotency-Key": "test-second-export"})
        self.assertEqual(replay.json()["result_version"], second)
        self.assertEqual(self.client.get(path + "/transcript").json()["words"][0]["text"], "Corrected")
        self.assertEqual(self.client.get("/api/wallet/balance").json()["available"],
                         10 - wallet.rate(draft["duration"], "original"))


class RecoveryTests(unittest.TestCase):
    def test_interrupted_job_requeues_and_exhausted_job_releases_trial(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(service, "ROOT", Path(folder)), patch.object(wallet, "STARS", 15):
            service.init()
            with service.db() as conn:
                for index, count in enumerate((2, 3), start=1):
                    pid = f"cutora-{index}"
                    now = int(time.time())
                    conn.execute("INSERT INTO projects(id,owner,name,status,created,duration,attempts,expires) "
                                 "VALUES(?,?,?,'RENDERING',?,6,?,?)", (pid, index, "test.mp4", now, count, now + 900))
                    wallet.reserve(conn, index, pid, wallet.quote(conn, index, 6, "9:16", "glass"))
            service.init()
            with service.db() as conn:
                states = dict(conn.execute("SELECT id,status FROM projects"))
                self.assertEqual(states, {"cutora-1":"QUEUED", "cutora-2":"FAILED"})
                self.assertFalse(wallet.trial_available(conn, 1))
                self.assertTrue(wallet.trial_available(conn, 2))
