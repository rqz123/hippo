#!/usr/bin/env python3
"""tg-sim — end-to-end Telegram simulator for Hippo.

Starts a private copy of the whole platform (gateway, ourcents, thread, brain) on
ports 18000-18003 with a throw-away data directory, plus a fake Telegram Bot API on
18081 that the gateway long-polls. Virtual Telegram users join through real invite
links, then scenarios (scenarios.yaml) are replayed and Hippo's replies checked.
Your real data and the real bot are never touched.

    services/gateway/.venv/bin/python scripts/tg-sim/sim.py               # all scenarios
    services/gateway/.venv/bin/python scripts/tg-sim/sim.py -g finance    # one group
    services/gateway/.venv/bin/python scripts/tg-sim/sim.py -s add_expense_single
    services/gateway/.venv/bin/python scripts/tg-sim/sim.py --push-only   # reminder push + button round trip
    services/gateway/.venv/bin/python scripts/tg-sim/sim.py --ai local    # all AI on this machine (Earshot)
                                    # (uses the real Earshot model heavily: only while Earshot is idle)

Most intents need OPENAI_API_KEY in .env (intent detection, reminder time parsing);
without it many scenarios fail by design, but --push-only still runs.
"""

import argparse
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import uvicorn
import yaml
from fastapi import FastAPI, Request

REPO = Path(__file__).resolve().parents[2]
TOKEN = "SIM:TOKEN"
BOT_ID, BOT_USERNAME = 4242, "hippo_sim_bot"
PORTS = {"gateway": 18000, "ourcents": 18001, "thread": 18002, "brain": 18003}
FAKE_TG_PORT = 18081


# ── Fake Telegram Bot API ─────────────────────────────────────────────────────

class FakeTelegram:
    def __init__(self):
        self.cond = threading.Condition()
        self.updates: list[dict] = []
        self.sent: list[dict] = []          # every sendMessage body
        self.next_update = 1
        self.next_msg = 1
        self.app = FastAPI()

        @self.app.post("/bot{token}/{method}")
        def api(token: str, method: str, body: dict | None = None):
            return {"ok": True, "result": self.handle(method, body or {})}

        @self.app.get("/file/bot{token}/{path:path}")
        def file(token: str, path: str):
            return b""

    def handle(self, method: str, body: dict):
        if method == "getMe":
            return {"id": BOT_ID, "is_bot": True, "username": BOT_USERNAME}
        if method == "getUpdates":
            offset, timeout = body.get("offset") or 0, min(body.get("timeout") or 0, 5)
            deadline = time.time() + timeout
            with self.cond:
                while True:
                    ready = [u for u in self.updates if u["update_id"] >= offset]
                    if ready or time.time() >= deadline:
                        return ready
                    self.cond.wait(deadline - time.time())
        if method == "sendMessage":
            with self.cond:
                self.next_msg += 1
                self.sent.append({**body, "message_id": self.next_msg})
                self.cond.notify_all()
                return {"message_id": self.next_msg}
        return True

    def push_update(self, update: dict) -> None:
        with self.cond:
            update["update_id"] = self.next_update
            self.next_update += 1
            self.updates.append(update)
            self.cond.notify_all()

    def wait_reply(self, chat_id: str, after: int, timeout: float, contains: str | None = None) -> dict | None:
        deadline = time.time() + timeout
        with self.cond:
            while True:
                for m in self.sent[after:]:
                    if str(m["chat_id"]) == str(chat_id) and (contains is None or contains in m["text"]):
                        return m
                if time.time() >= deadline:
                    return None
                self.cond.wait(deadline - time.time())


# ── Platform processes ────────────────────────────────────────────────────────

def load_env() -> dict:
    env = dict(os.environ)
    dotenv = REPO / ".env"
    if dotenv.exists():
        for line in dotenv.read_text().splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                env.setdefault(k.strip(), v.strip())
    return env


def start_platform(data: Path, logs: Path, ai: str = "cloud") -> list[subprocess.Popen]:
    env = load_env()
    earshot = {} if ai == "local" else {"EARSHOT_URL": "http://127.0.0.1:9", "EARSHOT_LLM_KEY": ""}
    env.update({
        "SECRET_KEY": env.get("SECRET_KEY") or "sim-secret",
        "ADMIN_USERNAME": "admin", "ADMIN_PASSWORD": "sim-password",
        "OURCENTS_API_KEY": "sim-oc", "THREAD_API_KEY": "sim-th", "BRAIN_API_KEY": "sim-br",
        "HIPPO_INTERNAL_KEY": "sim-int",
        "TELEGRAM_BOT_TOKEN": TOKEN, "TELEGRAM_API_BASE": f"http://127.0.0.1:{FAKE_TG_PORT}",
        "TELEGRAM_POLL_TIMEOUT": "2",
        "DATABASE_URL": f"sqlite:///{data}/hippo.db",
        "OURCENTS_DATABASE_PATH": f"{data}/ourcents.db",
        "OURCENTS_RECEIPTS_STORAGE_PATH": f"{data}/receipts", "OURCENTS_TEMP_UPLOAD_PATH": f"{data}/temp",
        "THREAD_DATABASE_URL": f"sqlite:///{data}/thread.db",
        "BRAIN_DATABASE_URL": f"sqlite:///{data}/brain.db", "QDRANT_URL": ":memory:",
        "OURCENTS_URL": f"http://127.0.0.1:{PORTS['ourcents']}/api/ourcents",
        "THREAD_URL": f"http://127.0.0.1:{PORTS['thread']}/api/thread",
        "BRAIN_URL": f"http://127.0.0.1:{PORTS['brain']}",
        "GATEWAY_URL": f"http://127.0.0.1:{PORTS['gateway']}",
        "STT_PROVIDER": "mock",
        "LOG_DIR": str(logs),
        **earshot,  # --ai cloud: never the real Earshot
    })
    procs = []
    apps = {"gateway": "app.main:app", "ourcents": "main:app", "thread": "main:app", "brain": "main:app"}
    for name, target in apps.items():
        cwd = REPO / "services" / name
        log = open(logs / f"{name}.log", "w")
        procs.append(subprocess.Popen(
            [str(cwd / ".venv/bin/uvicorn"), target, "--host", "127.0.0.1", "--port", str(PORTS[name])],
            cwd=cwd, env=env, stdout=log, stderr=subprocess.STDOUT, start_new_session=True,
        ))
    health = {"gateway": "/health", "ourcents": "/api/ourcents/health",
              "thread": "/api/thread/health", "brain": "/api/brain/health"}
    for name, path in health.items():
        for _ in range(60):
            try:
                if httpx.get(f"http://127.0.0.1:{PORTS[name]}{path}", timeout=1).status_code == 200:
                    break
            except Exception:
                pass
            time.sleep(1)
        else:
            stop_platform(procs)
            raise SystemExit(f"{name} did not start — see {logs / (name + '.log')}")
    return procs


def stop_platform(procs):
    for p in procs:
        try:
            os.killpg(p.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
    for p in procs:
        try:
            p.wait(timeout=10)
        except subprocess.TimeoutExpired:
            os.killpg(p.pid, signal.SIGKILL)


# ── Simulation ────────────────────────────────────────────────────────────────

class Sim:
    def __init__(self, tg: FakeTelegram, reply_timeout: float, ai: str = "cloud"):
        self.tg = tg
        self.ai = ai
        self.timeout = reply_timeout
        self.users: dict[str, int] = {}   # scenario "phone" → Telegram user id
        self.msg_id = 100

    def send(self, tg_user: int, text: str, chat_id: int | None = None, chat_type: str = "private",
             contains: str | None = None) -> dict | None:
        self.msg_id += 1
        mark = len(self.tg.sent)
        chat = chat_id if chat_id is not None else tg_user
        self.tg.push_update({"message": {
            "message_id": self.msg_id, "date": int(time.time()), "text": text,
            "from": {"id": tg_user, "is_bot": False, "first_name": f"User{tg_user}", "username": f"u{tg_user}"},
            "chat": {"id": chat, "type": chat_type},
        }})
        return self.tg.wait_reply(str(chat), mark, self.timeout, contains)

    def press(self, tg_user: int, reply: dict, index: int) -> dict | None:
        btn = reply["reply_markup"]["inline_keyboard"][0][index]
        mark = len(self.tg.sent)
        self.tg.push_update({"callback_query": {
            "id": f"cb{time.time()}", "from": {"id": tg_user, "first_name": "U"}, "data": btn["callback_data"],
            "message": {"message_id": reply["message_id"], "chat": {"id": tg_user, "type": "private"}},
        }})
        return self.tg.wait_reply(str(tg_user), mark, self.timeout)

    def onboard(self, phones: list[str]) -> None:
        gw = f"http://127.0.0.1:{PORTS['gateway']}"
        token = httpx.post(f"{gw}/api/auth/login", data={"username": "admin", "password": "sim-password"}).json()["access_token"]
        h = {"Authorization": f"Bearer {token}"}
        for feature in ("chat", "stt", "vision", "embedding"):
            httpx.put(f"{gw}/api/hippo/ai-settings", headers=h, json={"feature": feature, "mode": self.ai})
        invite = httpx.post(f"{gw}/api/hippo/bootstrap", headers=h,
                            json={"family_name": "Sim Family", "admin_name": "Admin"}).json()
        admin_id = 7000
        r = self.send(admin_id, f"/start {invite['token_id']}", contains="admin")
        assert r and "admin" in r["text"], f"admin bootstrap failed: {r}"
        self.users["admin"] = admin_id
        for i, phone in enumerate(phones, 1):
            uid = 7000 + i
            card = self.send(admin_id, f"/invite {phone}", contains="start=")
            tok = card["text"].split("start=")[1].split()[0]
            r = self.send(uid, f"/start {tok}", contains="Welcome")
            assert r and "Welcome" in r["text"], f"join failed for {phone}: {r}"
            self.users[phone] = uid
        time.sleep(12)  # let the onboarding script (4 messages, 2 s apart) finish before scenarios
        print(f"  onboarded admin + {len(phones)} user(s)")

    def run_scenario(self, sc: dict) -> tuple[bool, str]:
        for step in sc["steps"]:
            if step.get("pause"):
                time.sleep(float(step["pause"]))
            uid = self.users[step["phone"]]
            if step.get("no_wait"):
                self.msg_id += 1
                self.tg.push_update({"message": {"message_id": self.msg_id, "date": 0, "text": step["send"],
                                     "from": {"id": uid, "is_bot": False, "first_name": "U"},
                                     "chat": {"id": uid, "type": "private"}}})
                continue
            reply = self.send(uid, step["send"])
            if step.get("expect_none"):
                if reply is not None:
                    return False, f"expected no reply to {step['send']!r}, got {reply['text'][:80]!r}"
                continue
            if reply is None:
                return False, f"no reply to {step['send']!r}"
            want = step.get("expect_contains")
            if want and str(want).lower() not in reply["text"].lower():
                return False, f"{step['send']!r} → {reply['text'][:120]!r} (missing {want!r})"
        return True, ""

    def push_round_trip(self) -> tuple[bool, str]:
        """A due reminder: Brain fires it → Telegram buttons → press ✅ → Thread acknowledges."""
        from jose import jwt
        env = load_env()
        user = self.users["admin"]
        gw = f"http://127.0.0.1:{PORTS['gateway']}"
        token = httpx.post(f"{gw}/api/auth/login", data={"username": "admin", "password": "sim-password"}).json()["access_token"]
        users = httpx.get(f"{gw}/api/hippo/users", headers={"Authorization": f"Bearer {token}"}).json()
        hippo_uid = next(u["id"] for u in users if any(b["address"] == str(user) for b in u["bindings"]))
        jwt_tok = jwt.encode({"sub": "sim", "exp": datetime.now(timezone.utc) + timedelta(hours=1)},
                             env.get("SECRET_KEY") or "sim-secret", algorithm="HS256")
        fire_at = (datetime.now(timezone.utc) + timedelta(seconds=5)).isoformat()
        r = httpx.post(f"http://127.0.0.1:{PORTS['thread']}/api/thread/threads",
                       headers={"Authorization": f"Bearer {jwt_tok}"},
                       json={"content": "交水费 (sim)", "category": "routine", "triggerSource": hippo_uid,
                             "trigger": {"type": "once", "fire_at": fire_at, "cron": None, "location": None,
                                         "ack_status": "pending", "ack_timeout_at": None}})
        if r.status_code != 200:
            return False, f"thread create failed: {r.status_code} {r.text[:120]}"
        mark = len(self.tg.sent)
        push = self.tg.wait_reply(str(user), mark, 90)  # Brain's trigger monitor runs every 60 s
        if push is None:
            return False, "Brain never pushed the reminder"
        if "交水费" not in push["text"] or not push.get("reply_markup"):
            return False, f"unexpected push {push}"
        ack = self.press(user, push, 0)
        if ack is None or "Confirmed" not in ack["text"]:
            return False, f"✅ button did not acknowledge: {ack}"
        return True, ""


    def earshot_round_trip(self) -> tuple[bool, str]:
        """Earshot with 接入大脑 (real HippoClient + ConversationEngine): ask, push → spoken, "知道了" ack."""
        import json as _json
        earshot_py = Path.home() / "projects/earshot/bench/.venv/bin/python"
        if not earshot_py.exists():
            return True, "skipped (Earshot venv not found)"
        gw = f"http://127.0.0.1:{PORTS['gateway']}"
        token = httpx.post(f"{gw}/api/auth/login", data={"username": "admin", "password": "sim-password"}).json()["access_token"]
        h = {"Authorization": f"Bearer {token}"}
        users = httpx.get(f"{gw}/api/hippo/users", headers=h).json()
        admin = next(u for u in users if any(b["address"] == str(self.users["admin"]) for b in u["bindings"]))
        dev = httpx.post(f"{gw}/api/hippo/earshot/devices", headers=h,
                         json={"device_id": "earshot-sim", "user_id": admin["id"]}).json()
        env = {**os.environ, "HIPPO_URL": gw, "HIPPO_DEVICE_ID": "earshot-sim", "HIPPO_DEVICE_KEY": dev["api_key"],
               "PUSH_KEY": "sim-int", "PUSH_USER": admin["id"]}
        r = subprocess.run([str(earshot_py), str(Path(__file__).parent / "earshot_probe.py")],
                           env=env, capture_output=True, text=True, timeout=120)
        try:
            res = _json.loads(r.stdout.strip().splitlines()[-1])
        except Exception:
            return False, f"probe failed: {r.stderr[-400:]}"
        problems = []
        if not res.get("connected"):
            problems.append("socket not connected")
        ask = res.get("ask") or {}
        if not ask.get("text") or ask.get("by") != "hippo":
            problems.append(f"ask gave no Hippo reply {ask}")
        if res.get("push") != "sim 提醒：喝水" or not res.get("reply_window"):
            problems.append(f"push {res.get('push')} window={res.get('reply_window')}")
        if (res.get("ack") or {}).get("hippo_by") != "action":
            problems.append(f"spoken ack {res.get('ack')}")
        print(f"    ask → {(res.get('ask') or {}).get('text')!r}; ack → {(res.get('ack') or {}).get('text')!r}")
        return (not problems), "; ".join(problems)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("-g", "--group", help="only scenarios of this group")
    ap.add_argument("-s", "--scenario", action="append", help="only these scenario names")
    ap.add_argument("--push-only", action="store_true",
                    help="only the reminder push / button round trip and the Earshot round trip")
    ap.add_argument("--timeout", type=float, default=25, help="seconds to wait for each reply")
    ap.add_argument("--keep", action="store_true", help="keep the temp data/log directory")
    ap.add_argument("--ai", choices=("cloud", "local"), default="cloud",
                    help="AI for every feature: cloud (OpenAI) or local (this machine's Earshot must run)")
    args = ap.parse_args()

    scenarios = yaml.safe_load((Path(__file__).parent / "scenarios.yaml").read_text())["scenarios"]
    if args.group:
        scenarios = [s for s in scenarios if s.get("group") == args.group]
    if args.scenario:
        scenarios = [s for s in scenarios if s["name"] in args.scenario]
    if args.push_only:
        scenarios = []
    if args.ai == "local":
        # --ai local drives the real Earshot's model hundreds of times: never during a session
        # (captions or conversation share that model, one generation at a time).
        url = load_env().get("EARSHOT_URL", "http://127.0.0.1:8080").rstrip("/")
        try:
            state = httpx.get(f"{url}/api/state", timeout=3).json().get("state")
        except Exception:
            state = None
        if state not in ("ready", "idle"):
            raise SystemExit(f"Earshot is {state or 'not reachable'}: --ai local needs it idle (no session running)")
    phones = sorted({st["phone"] for s in scenarios for st in s["steps"]})

    tmp = Path(tempfile.mkdtemp(prefix="tg-sim-"))
    (tmp / "logs").mkdir()
    tg = FakeTelegram()
    server = uvicorn.Server(uvicorn.Config(tg.app, host="127.0.0.1", port=FAKE_TG_PORT, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    print(f"tg-sim: data+logs in {tmp}")
    procs = start_platform(tmp, tmp / "logs", args.ai)
    results = []
    try:
        sim = Sim(tg, args.timeout, args.ai)
        sim.onboard(phones)
        for sc in scenarios:
            ok, why = sim.run_scenario(sc)
            results.append((sc["name"], ok, why))
            print(f"  {'✓' if ok else '✗'} {sc['name']}" + (f" — {why}" if why else ""))
        for name, check in (("reminder_push_button_ack", sim.push_round_trip),
                            ("earshot_round_trip", sim.earshot_round_trip)):
            ok, why = check()
            results.append((name, ok, why))
            print(f"  {'✓' if ok else '✗'} {name}" + (f" — {why}" if why else ""))
    finally:
        stop_platform(procs)
        server.should_exit = True
        if not args.keep and all(ok for _, ok, _ in results):
            shutil.rmtree(tmp, ignore_errors=True)
    passed = sum(ok for _, ok, _ in results)
    print(f"\n{passed}/{len(results)} passed" + ("" if passed == len(results) else f" — logs: {tmp / 'logs'}"))
    sys.exit(0 if passed == len(results) else 1)


if __name__ == "__main__":
    main()
