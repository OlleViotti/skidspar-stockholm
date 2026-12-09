"""Hämtar senaste status för varje konstsnöspår med Claude + webbsökning
och skriver resultatet till status.json. Körs av GitHub Actions."""

import json
import os
import re
import sys
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import anthropic

ROOT = os.path.dirname(os.path.abspath(__file__))
MODEL = os.environ.get("CLAUDE_MODEL", "claude-sonnet-5-5")
TZ = ZoneInfo("Europe/Stockholm")
VALID = {"open", "partly", "closed", "unknown"}
LEARNED_DAYS = 21  # inlärda källor som inte gett något på så här många dagar glöms bort

PROMPT = """Idag är {today}. Ta reda på den senaste statusen för konstsnöspåret
{name} ({area}) inför skidsäsongen {season}.

Börja med de här källorna, i den här ordningen (de översta har gett svar senast),
sök sedan vidare (kommun, klubb, skidspår.se, lokalnyheter):
{sources}

Regler:
- Använd bara uppgifter du faktiskt hittar i sökresultaten. Gissa aldrig.
- Gamla uppgifter från förra säsongen räknas inte som aktuell status.
- Om du inte hittar något från den här säsongen: status "unknown".
- Skriv "text" opersonligt, som en statusrad på en karta. Aldrig "jag" eller "vi".
  Exempel: "Ingen uppgift hittades från säsongen 2026/2027." eller
  "Öppet sedan 3 december, 1,5 km klassiskt och skate."

Svara till sist med ENBART ett JSON-objekt, utan annan text, i exakt detta format:
{{"status": "open|partly|closed|unknown",
  "text": "1-2 korta meningar på svenska om läget",
  "date": "YYYY-MM-DD som uppgiften är daterad, eller null",
  "url": "länk till sidan där uppgiften står"}}"""


def load_json(name, default):
    path = os.path.join(ROOT, name)
    if not os.path.exists(path):
        return default
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def write_json(name, data):
    with open(os.path.join(ROOT, name), "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")


def track_sources(track, learned):
    """Inlärda källor (senast träffade först), sedan grundkällorna. Inga dubbletter."""
    hits = learned.get(track["id"], {})
    ranked = sorted(hits, key=lambda u: hits[u]["last_hit"], reverse=True)
    out = []
    for url in ranked + track["sources"]:
        if url not in out:
            out.append(url)
    return out


def remember_source(learned, track_id, url, today):
    """Spara en adress som gav en daterad status."""
    entry = learned.setdefault(track_id, {}).setdefault(url, {"first_seen": today, "hits": 0})
    entry["hits"] += 1
    entry["last_hit"] = today


def prune_sources(learned, today):
    """Stryk inlärda källor som inte gett något de senaste LEARNED_DAYS dagarna."""
    limit = date.fromisoformat(today) - timedelta(days=LEARNED_DAYS)
    for track_id in list(learned):
        kept = {u: e for u, e in learned[track_id].items()
                if date.fromisoformat(e["last_hit"]) >= limit}
        if kept:
            learned[track_id] = kept
        else:
            del learned[track_id]


def should_replace(old, new):
    """Avgör om ett nytt svar får ersätta den status som redan finns."""
    if not old:
        return True
    if new["status"] == "unknown" and old.get("status") != "unknown":
        return False  # "okänt" skriver aldrig över en känd status
    if old.get("date") and not new["date"]:
        return False  # en odaterad uppgift ersätter aldrig en daterad
    if old.get("date") and new["date"] < old["date"]:
        return False  # en äldre uppgift ersätter aldrig en nyare
    return True


def season_label(now):
    start = now.year if now.month >= 7 else now.year - 1
    return f"{start}/{start + 1}"


def run_search(client, prompt):
    """Kör en fråga med webbsökning. Fortsätter om API:t pausar turen."""
    messages = [{"role": "user", "content": prompt}]
    tools = [{"type": "web_search_20250305", "name": "web_search", "max_uses": 6}]
    for _ in range(4):
        msg = client.messages.create(
            model=MODEL, max_tokens=2000, tools=tools, messages=messages
        )
        if msg.stop_reason != "pause_turn":
            return "".join(b.text for b in msg.content if b.type == "text")
        messages.append({"role": "assistant", "content": msg.content})
    raise RuntimeError("Sökningen blev aldrig klar")


def parse_answer(text):
    """Plockar ut sista JSON-objektet ur svaret och kontrollerar fälten."""
    blocks = re.findall(r"\{[^{}]*\}", text, re.S)
    if not blocks:
        raise ValueError("Inget JSON i svaret")
    data = json.loads(blocks[-1])
    if data.get("status") not in VALID:
        raise ValueError(f"Okänd status: {data.get('status')}")
    url = data.get("url") or ""
    if not url.startswith("http"):
        raise ValueError("Saknar giltig länk")
    when = data.get("date")
    if when is not None and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(when)):
        when = None
    return {
        "status": data["status"],
        "text": str(data.get("text", "")).strip()[:400],
        "date": when,
        "url": url,
    }


def main():
    now = datetime.now(TZ)
    tracks = load_json("spar.json", [])
    status = load_json("status.json", {"tracks": {}})
    learned = load_json("sources.json", {})
    today = now.strftime("%Y-%m-%d")
    client = anthropic.Anthropic()
    errors = 0

    for t in tracks:
        prompt = PROMPT.format(
            today=today,
            name=t["name"],
            area=t["area"],
            season=season_label(now),
            sources="\n".join(f"- {u}" for u in track_sources(t, learned)),
        )
        try:
            new = parse_answer(run_search(client, prompt))
        except Exception as e:  # behåll förra statusen om något går fel
            errors += 1
            print(f"{t['id']}: misslyckades ({e}), behåller förra statusen", file=sys.stderr)
            continue
        if new["date"] and new["status"] != "unknown":
            remember_source(learned, t["id"], new["url"], today)
        old = status["tracks"].get(t["id"])
        if not should_replace(old, new):
            print(f"{t['id']}: fick {new['status']} ({new['date']}), "
                  f"behåller {old['status']} ({old.get('date')})")
            continue
        status["tracks"][t["id"]] = new
        print(f"{t['id']}: {new['status']} ({new['date']})")

    status["updated"] = now.isoformat(timespec="minutes")
    write_json("status.json", status)
    prune_sources(learned, today)
    write_json("sources.json", learned)

    if errors == len(tracks):
        sys.exit("Alla sökningar misslyckades")


if __name__ == "__main__":
    main()
