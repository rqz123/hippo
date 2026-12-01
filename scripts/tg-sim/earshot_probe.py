"""Earshot side of tg-sim: Earshot with 接入大脑 (HippoClient + ConversationEngine) against a gateway.

Run with Earshot's own venv (it has aiohttp/requests):
    EARSHOT_APP=~/projects/earshot/app HIPPO_URL=... HIPPO_DEVICE_ID=... HIPPO_DEVICE_KEY=... \
    PUSH_KEY=<internal key> PUSH_USER=<usr_...> <earshot venv python> earshot_probe.py
Prints one JSON object with the results.
"""
import json
import os
import sys
import threading
import time

sys.path.insert(0, os.path.expanduser(os.environ.get("EARSHOT_APP", "~/projects/earshot/app")))
import requests  # noqa: E402

from earshot_captions.hippo import HippoClient  # noqa: E402
from earshot_captions.conversation import ConversationEngine  # noqa: E402

out = {}
events = []
answered = threading.Condition()


def emit(ev):
    with answered:
        events.append(ev)
        answered.notify_all()


def wait_answer(sid_count, timeout=40):
    """The ans event of the sid_count-th line (seg ids are 0, 1, 2 …)."""
    end = time.time() + timeout
    with answered:
        while time.time() < end:
            for ev in events:
                if ev["t"] == "ans" and ev["id"] == sid_count and ev.get("done"):
                    return ev
            answered.wait(0.2)
    return None


engine = None
client = HippoClient(on_say=lambda f: engine.announce(f.get("text") or f.get("display"), f.get("id")),
                     state=lambda: {"hippo": True, "mode": "conversation", "state": "running",
                                    "accepting_pushes": True})  # a Conversation session with 接入大脑
engine = ConversationEngine(None, None, emit, voice=lambda: False,  # no page speaks: shown = spoken
                            answerer=client.ask, on_push_spoken=client.spoken)
threading.Thread(target=engine._worker, daemon=True).start()
client.start()
for _ in range(50):
    if client.connected:
        break
    time.sleep(0.2)
out["connected"] = client.connected

# 1. A question with 接入大脑 → Hippo answers
engine.ask("记一下 sim 测试 wifi 密码 1234")
ans = wait_answer(0)
out["ask"] = {"text": ans and ans["text"], "by": ans and ans.get("by"), "hippo_by": (client.last_reply or {}).get("by")}

# 2. Hippo pushes a reminder → announced (seg 1) → reported spoken
requests.post(
    os.environ["HIPPO_URL"] + "/api/internal/push",
    headers={"X-Hippo-API-Key": os.environ["PUSH_KEY"]},
    json={"user_id": os.environ["PUSH_USER"], "message": "🔔 sim 提醒：喝水", "source_service": "sim",
          "kind": "reminder",
          "actions": [{"label": "✅ 完成", "intent": "acknowledge_reminder", "entities": {"short_id": 999}}]},
    timeout=10,
)
push = wait_answer(1, timeout=10)
out["push"] = push and push["text"]
time.sleep(0.3)
out["reply_window"] = client.last_push is not None

# 3. "知道了" right after → answers that reminder (its ✅ action)
engine.ask("知道了")
ack = wait_answer(2)
out["ack"] = {"text": ack and ack["text"], "hippo_by": (client.last_reply or {}).get("by")}
client.stop()
engine.q.put(None)
print(json.dumps(out, ensure_ascii=False))
