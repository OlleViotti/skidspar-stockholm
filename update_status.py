"""Hämtar senaste status för varje konstsnöspår med Claude + webbsökning
och skriver resultatet till status.json. Körs av GitHub Actions."""

import json
import os
import re
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

import anthropic

ROOT = os.path.dirname(os.path.abspath(__file__))
MODEL = os.environ.get("CLAUDE_MODEL", "claude-sonnet-5-5")
TZ = ZoneInfo("Europe/Stockholm")
VALID = {"open", "partly", "closed", "unknown"}

PROMPT = """Idag är {today}. Ta reda på den senaste statusen för konstsnöspåret
{name} ({area}) inför skidsäsongen {season}.

Börja med de här källorna, sök sedan vidare (kommun, klubb, skidspår.se, lokalnyheter):
{sources}

Regler:
- Använd bara uppgifter du faktiskt hittar i sökresultaten. Gissa aldrig.
- Gamla uppgifter från förra säsongen räknas inte som aktuell status.
- Om du inte hittar något från den här säsongen: status "unknown".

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
    date = data.get("date")
    if date is not None and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(date)):
        date = None
    return {
        "status": data["status"],
        "text": str(data.get("text", "")).strip()[:400],
        "date": date,
        "url": url,
    }


def main():
    now = datetime.now(TZ)
    tracks = load_json("spar.json", [])
    status = load_json("status.json", {"tracks": {}})
    client = anthropic.Anthropic()
    errors = 0

    for t in tracks:
        prompt = PROMPT.format(
            today=now.strftime("%Y-%m-%d"),
            name=t["name"],
            area=t["area"],
            season=season_label(now),
            sources="\n".join(f"- {u}" for u in t["sources"]),
        )
        try:
            new = parse_answer(run_search(client, prompt))
        except Exception as e:  # behåll förra statusen om något går fel
            errors += 1
            print(f"{t['id']}: misslyckades ({e}), behåller förra statusen", file=sys.stderr)
            continue
        old = status["tracks"].get(t["id"])
        # En ny "unknown" ska inte skriva över en känd status från samma säsong.
        if new["status"] == "unknown" and old and old.get("status") != "unknown":
            print(f"{t['id']}: inget nytt, behåller {old['status']}")
            continue
        status["tracks"][t["id"]] = new
        print(f"{t['id']}: {new['status']} ({new['date']})")

    status["updated"] = now.isoformat(timespec="minutes")
    with open(os.path.join(ROOT, "status.json"), "w", encoding="utf-8") as f:
        json.dump(status, f, ensure_ascii=False, indent=2)
        f.write("\n")

    if errors == len(tracks):
        sys.exit("Alla sökningar misslyckades")


if __name__ == "__main__":
    main()
