"""WhatsApp-Assistent: beantwortet Kundennachrichten auf WhatsApp Business automatisch mit Claude.

Ablauf:
  1. Meta schickt jede neue WhatsApp-Nachricht an POST /webhook.
  2. Wir prüfen die Signatur, merken uns die Nachricht und antworten sofort mit 200.
  3. Im Hintergrund erzeugt Claude eine Antwort (mit Gesprächsverlauf + geschaeftsinfo.md).
  4. Die Antwort geht per WhatsApp Cloud API an den Kunden zurück.
  5. Kann Claude etwas nicht selbst beantworten, bekommst du eine Benachrichtigung.
"""

import hashlib
import hmac
import json
import logging
import os
import sqlite3
import threading
from pathlib import Path

import anthropic
import httpx
from dotenv import load_dotenv
from fastapi import BackgroundTasks, FastAPI, HTTPException, Request
from fastapi.responses import PlainTextResponse

load_dotenv()
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("whatsapp-assistent")

BASE_DIR = Path(__file__).parent
MODEL = os.getenv("CLAUDE_MODEL", "claude-opus-5-5")
WA_TOKEN = os.environ["WHATSAPP_TOKEN"]
WA_PHONE_ID = os.environ["WHATSAPP_PHONE_NUMBER_ID"]
WA_APP_SECRET = os.environ["WHATSAPP_APP_SECRET"]
WA_VERIFY_TOKEN = os.environ["WHATSAPP_VERIFY_TOKEN"]
GRAPH_VERSION = os.getenv("GRAPH_API_VERSION", "v23.0")
OWNER_NUMBER = os.getenv("OWNER_WHATSAPP_NUMBER", "")
HISTORY_LIMIT = 20  # so viele letzte Nachrichten pro Kunde bekommt Claude als Kontext

client = anthropic.Anthropic()  # liest ANTHROPIC_API_KEY
app = FastAPI()

# ---------------------------------------------------------------- Speicher (SQLite)
_db_lock = threading.Lock()
_db = sqlite3.connect(BASE_DIR / "verlauf.db", check_same_thread=False)
_db.executescript(
    """
    CREATE TABLE IF NOT EXISTS messages (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        customer TEXT NOT NULL,
        role TEXT NOT NULL,          -- 'user' (Kunde) oder 'assistant' (Antwort)
        text TEXT NOT NULL,
        created_at TEXT DEFAULT CURRENT_TIMESTAMP
    );
    CREATE TABLE IF NOT EXISTS seen (wa_message_id TEXT PRIMARY KEY);
    CREATE TABLE IF NOT EXISTS paused (customer TEXT PRIMARY KEY);
    """
)


def db(query: str, params: tuple = ()) -> list:
    with _db_lock:
        cur = _db.execute(query, params)
        _db.commit()
        return cur.fetchall()


def already_seen(wa_message_id: str) -> bool:
    """Meta schickt Webhooks manchmal doppelt – jede Nachricht nur einmal beantworten."""
    with _db_lock:
        try:
            _db.execute("INSERT INTO seen VALUES (?)", (wa_message_id,))
            _db.commit()
            return False
        except sqlite3.IntegrityError:
            return True


def history(customer: str) -> list[dict]:
    rows = db(
        "SELECT role, text FROM messages WHERE customer = ? ORDER BY id DESC LIMIT ?",
        (customer, HISTORY_LIMIT),
    )
    msgs = [{"role": r, "content": t} for r, t in reversed(rows)]
    # Die API verlangt, dass der Verlauf mit einer Kundennachricht beginnt
    while msgs and msgs[0]["role"] != "user":
        msgs.pop(0)
    # Aufeinanderfolgende Nachrichten derselben Rolle zusammenfassen
    merged: list[dict] = []
    for m in msgs:
        if merged and merged[-1]["role"] == m["role"]:
            merged[-1]["content"] += "\n" + m["content"]
        else:
            merged.append(dict(m))
    return merged


# ---------------------------------------------------------------- Claude
SYSTEM_TEMPLATE = """Du bist der freundliche WhatsApp-Assistent eines kleinen Unternehmens und \
antwortest im Namen des Inhabers auf Kundennachrichten.

Regeln:
- Antworte in der Sprache des Kunden, kurz und natürlich wie in einem WhatsApp-Chat \
(meist 1–4 Sätze, keine Überschriften, kein Markdown).
- Nutze ausschließlich die Informationen unten. Erfinde keine Preise, Termine, Zusagen oder Fakten.
- Wenn du etwas nicht sicher beantworten kannst, oder es um Rabatte, Reklamationen, feste Termine \
oder etwas Persönliches geht: Sag dem Kunden freundlich, dass sich der Inhaber persönlich meldet, \
und setze needs_human auf true. Fasse in owner_note kurz zusammen, was der Kunde möchte.
- Gib nicht vor, ein Mensch zu sein. Fragt jemand direkt, sag ehrlich, dass du ein digitaler Assistent bist.

Informationen über das Geschäft:
<geschaeftsinfo>
{info}
</geschaeftsinfo>"""

REPLY_SCHEMA = {
    "type": "object",
    "properties": {
        "reply": {"type": "string", "description": "Die WhatsApp-Antwort an den Kunden"},
        "needs_human": {"type": "boolean", "description": "true, wenn der Inhaber sich selbst melden soll"},
        "owner_note": {"type": "string", "description": "Kurze Notiz für den Inhaber (leer, wenn nicht nötig)"},
    },
    "required": ["reply", "needs_human", "owner_note"],
    "additionalProperties": False,
}

FALLBACK_REPLY = "Danke für deine Nachricht! Ich melde mich so schnell wie möglich persönlich bei dir."


def generate_reply(customer: str) -> dict:
    info = (BASE_DIR / "geschaeftsinfo.md").read_text(encoding="utf-8")
    response = client.beta.messages.create(
        model=MODEL,
        max_tokens=4000,
        system=[{"type": "text", "text": SYSTEM_TEMPLATE.format(info=info), "cache_control": {"type": "ephemeral"}}],
        messages=history(customer),
        output_config={"effort": "low", "format": {"type": "json_schema", "schema": REPLY_SCHEMA}},
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
    )
    if response.stop_reason in ("refusal", "max_tokens"):
        log.warning("Keine verwertbare Antwort (stop_reason=%s) für %s", response.stop_reason, customer)
        return {"reply": FALLBACK_REPLY, "needs_human": True, "owner_note": "Automatische Antwort nicht möglich."}
    text = next(b.text for b in response.content if b.type == "text")
    return json.loads(text)


# ---------------------------------------------------------------- WhatsApp senden
def send_whatsapp(to: str, text: str) -> None:
    r = httpx.post(
        f"https://graph.facebook.com/{GRAPH_VERSION}/{WA_PHONE_ID}/messages",
        headers={"Authorization": f"Bearer {WA_TOKEN}"},
        json={"messaging_product": "whatsapp", "to": to, "type": "text", "text": {"body": text}},
        timeout=30,
    )
    if r.status_code >= 400:
        log.error("WhatsApp-Senden an %s fehlgeschlagen: %s %s", to, r.status_code, r.text)


def notify_owner(customer: str, name: str, note: str) -> None:
    if OWNER_NUMBER and OWNER_NUMBER != customer:
        send_whatsapp(OWNER_NUMBER, f"🔔 Bitte selbst antworten: {name} (+{customer})\n{note}")


# ---------------------------------------------------------------- Verarbeitung
def handle_message(customer: str, name: str, text: str) -> None:
    # Befehle von dir (Inhaber) an deine eigene Business-Nummer:
    #   "stop 4917..."  -> Assistent schweigt bei diesem Kunden (du übernimmst)
    #   "start 4917..." -> Assistent antwortet wieder
    if OWNER_NUMBER and customer == OWNER_NUMBER:
        parts = text.strip().split()
        if len(parts) == 2 and parts[0].lower() in ("stop", "start"):
            number = parts[1].lstrip("+")
            if parts[0].lower() == "stop":
                db("INSERT OR IGNORE INTO paused VALUES (?)", (number,))
            else:
                db("DELETE FROM paused WHERE customer = ?", (number,))
            send_whatsapp(OWNER_NUMBER, f"OK: Assistent für +{number} {'pausiert' if parts[0].lower() == 'stop' else 'aktiv'}.")
        return

    db("INSERT INTO messages (customer, role, text) VALUES (?, 'user', ?)", (customer, text))
    if db("SELECT 1 FROM paused WHERE customer = ?", (customer,)):
        log.info("Kunde %s ist pausiert – keine automatische Antwort", customer)
        return

    try:
        result = generate_reply(customer)
    except Exception:
        log.exception("Fehler bei Claude für %s", customer)
        result = {"reply": FALLBACK_REPLY, "needs_human": True, "owner_note": f"Technischer Fehler. Nachricht: {text}"}

    send_whatsapp(customer, result["reply"])
    db("INSERT INTO messages (customer, role, text) VALUES (?, 'assistant', ?)", (customer, result["reply"]))
    if result.get("needs_human"):
        notify_owner(customer, name, result.get("owner_note") or text)


# ---------------------------------------------------------------- Webhook
@app.get("/webhook")
def verify(request: Request):
    """Einmalige Bestätigung, wenn du den Webhook bei Meta einträgst."""
    p = request.query_params
    if p.get("hub.mode") == "subscribe" and p.get("hub.verify_token") == WA_VERIFY_TOKEN:
        return PlainTextResponse(p.get("hub.challenge", ""))
    raise HTTPException(status_code=403)


@app.post("/webhook")
async def receive(request: Request, background: BackgroundTasks):
    body = await request.body()
    expected = "sha256=" + hmac.new(WA_APP_SECRET.encode(), body, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, request.headers.get("X-Hub-Signature-256", "")):
        raise HTTPException(status_code=401, detail="Ungültige Signatur")

    payload = json.loads(body)
    for entry in payload.get("entry", []):
        for change in entry.get("changes", []):
            value = change.get("value", {})
            names = {c["wa_id"]: c.get("profile", {}).get("name", "") for c in value.get("contacts", [])}
            for msg in value.get("messages", []):
                if already_seen(msg["id"]):
                    continue
                customer = msg["from"]
                if msg.get("type") == "text":
                    background.add_task(handle_message, customer, names.get(customer, ""), msg["text"]["body"])
                else:
                    # Bilder, Sprachnachrichten usw. kann der Assistent nicht lesen
                    background.add_task(
                        send_whatsapp, customer,
                        "Danke! Ich kann hier leider nur Textnachrichten lesen. "
                        "Schreib mir dein Anliegen gern kurz als Text – oder ich melde mich persönlich.",
                    )
                    background.add_task(notify_owner, customer, names.get(customer, ""), f"Hat eine {msg.get('type')}-Nachricht geschickt.")
    return {"status": "ok"}  # Meta erwartet schnell eine 200-Antwort


@app.get("/")
def health():
    return {"status": "läuft"}
