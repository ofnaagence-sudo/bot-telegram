"""Programmation de posts Telegram (photo + description) avec Claude.

Fonctionnement :
- Tu envoies EN PRIVÉ à ton bot une photo avec une légende du type
  "demain 18h30 - Nouvelle collection dispo 🔥".
- Toutes les 10 minutes, GitHub lance ce script :
  1. il lit les nouvelles photos que tu as envoyées au bot,
  2. Claude extrait la date/heure et la description,
  3. le bot te confirme la programmation en privé,
  4. les posts dont l'heure est arrivée sont publiés dans le canal.
La file d'attente est gardée dans queue.json.
"""
import json
import os
import re
import subprocess
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

TOKEN = os.environ["TELEGRAM_TOKEN"]
CHANNEL = os.environ["TELEGRAM_CHAT_ID"]          # @moncanal ou -100xxxxxxxxxx
OWNER_ID = int(os.environ["TELEGRAM_OWNER_ID"])   # ton ID Telegram (seul toi peux programmer)
TZ = ZoneInfo("Europe/Paris")
API = f"https://api.telegram.org/bot{TOKEN}"
QUEUE = Path("queue.json")


def tg(method, **params):
    r = requests.post(f"{API}/{method}", json=params, timeout=30)
    data = r.json()
    if not data.get("ok"):
        raise RuntimeError(f"Telegram {method} : {data}")
    return data["result"]


def load():
    if QUEUE.exists():
        return json.loads(QUEUE.read_text(encoding="utf-8"))
    return {"offset": 0, "posts": []}


def save(state):
    QUEUE.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def ask_claude(message, now):
    """Demande à Claude (via Claude Code) l'heure et la description."""
    prompt = (
        f"Nous sommes le {now.strftime('%A %d/%m/%Y %H:%M')} (heure de Paris).\n"
        "Voici le message qui accompagne une photo à publier sur Telegram :\n"
        f"<<<{message}>>>\n\n"
        "Extrais la date et l'heure de publication demandées, et la description à publier "
        "(recopie-la telle quelle, sans la partie date/heure, sans rien inventer).\n"
        "Réponds UNIQUEMENT avec ce JSON :\n"
        '{"when": "AAAA-MM-JJTHH:MM", "description": "..."}\n'
        'Si aucune date/heure n\'est donnée, mets "when": null.'
    )
    res = subprocess.run(
        ["claude", "-p", prompt], capture_output=True, text=True, timeout=180
    )
    out = res.stdout
    print(f"[claude] code retour={res.returncode} sortie={out[:300]!r} erreurs={res.stderr[:300]!r}")
    match = re.search(r"\{.*\}", out, re.S)
    if not match:
        raise ValueError(f"Réponse de Claude illisible : {(out or res.stderr)[:300]}")
    return json.loads(match.group(0))


def read_new_messages(state, now):
    updates = tg("getUpdates", offset=state["offset"], timeout=0)
    print(f"[bot] {len(updates)} nouveau(x) message(s)")
    for u in updates:
        state["offset"] = u["update_id"] + 1
        msg = u.get("message")
        if not msg:
            print(f"[bot] mise à jour ignorée (type : {[k for k in u if k != 'update_id']})")
            continue
        if msg["from"]["id"] != OWNER_ID:
            print("[bot] message ignoré : il ne vient pas du propriétaire (TELEGRAM_OWNER_ID)")
            continue  # on ignore tout ce qui ne vient pas de toi
        print(f"[bot] message du propriétaire, contenu : {[k for k in msg if k in ('photo','document','text','caption')]}")
        if "photo" not in msg:
            tg("sendMessage", chat_id=OWNER_ID,
               text="Envoie-moi une photo avec en légende l'heure et la description 🙂")
            continue
        try:
            info = ask_claude(msg.get("caption", ""), now)
            if not info.get("when"):
                tg("sendMessage", chat_id=OWNER_ID, reply_to_message_id=msg["message_id"],
                   text="❓ Je n'ai pas trouvé l'heure. Renvoie la photo avec ex. « demain 18h30 - ta description ».")
                continue
            when = datetime.fromisoformat(info["when"]).replace(tzinfo=TZ)
            desc = (info.get("description") or "")[:1024]  # limite Telegram pour une légende
            state["posts"].append({
                "file_id": msg["photo"][-1]["file_id"],  # meilleure qualité
                "caption": desc,
                "when": when.isoformat(),
                "posted": False,
            })
            tg("sendMessage", chat_id=OWNER_ID, reply_to_message_id=msg["message_id"],
               text=f"✅ Programmé le {when.strftime('%d/%m à %H:%M')}\n\n{desc}")
        except Exception as e:  # on prévient sans bloquer les autres messages
            print(f"[bot] erreur : {e}")
            tg("sendMessage", chat_id=OWNER_ID, reply_to_message_id=msg["message_id"],
               text=f"⚠️ Erreur, renvoie la photo : {e}")


def publish_due(state, now):
    for p in state["posts"]:
        if not p["posted"] and datetime.fromisoformat(p["when"]) <= now:
            tg("sendPhoto", chat_id=CHANNEL, photo=p["file_id"], caption=p["caption"])
            p["posted"] = True
    # on ne garde que les posts à venir
    state["posts"] = [p for p in state["posts"] if not p["posted"]]


if __name__ == "__main__":
    now = datetime.now(TZ)
    state = load()
    try:
        read_new_messages(state, now)
        publish_due(state, now)
    finally:
        save(state)
