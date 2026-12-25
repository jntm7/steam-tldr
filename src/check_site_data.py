import json
import sys
from pathlib import Path
from event_reasons import PROMPT_VERSION as REASONS_VERSION, REASONS_FIELD, check_reason, event_facts, events_of, facts_hash
from export import from_json_data
from summarize import CHANGE_POINTS, find_comeback
from written_summary import PROMPT_VERSION, WRITTEN_FIELD, big_change_line, build_facts, check_answer, input_hash, rows

# Where the exported summaries live (same folder as export.py writes to)
SITE_DATA = Path(__file__).resolve().parent.parent / "site_data"

# Fields every game file must have, and the ones that are tables saved as columns + data
REQUIRED_FIELDS = ["appid", "name", "fetched_at", "score_desc", "pct_positive", "total_reviews", "sampled_reviews"]
TABLE_FIELDS = ["trend", "events", "playtime", "praise", "complaints", "recent_complaints", "playtime_complaints", "shown_reviews"]

# Problems with one game's fields and tables
def check_fields(data: dict) -> list[str]:
    problems = [f"missing field {field}" for field in REQUIRED_FIELDS if field not in data]
    for field in TABLE_FIELDS:
        table = data.get(field, "missing")
        if table == "missing":
            problems.append(f"missing table {field}")
        elif table is not None and not (isinstance(table, dict) and {"columns", "data"} <= table.keys()):
            problems.append(f"table {field} is not saved as columns + data")
    return problems

# Problems with the recent complaint changes and the comeback, on files exported since both were added
def check_changes(data: dict) -> list[str]:
    problems = []
    if "comeback" not in data:
        return ["has no comeback field; run src/export.py"]
    for row in rows(data["recent_complaints"]):
        move = row["pct"] - row["all_time_pct"]
        wrong = {"steady": False, "fading": move > -CHANGE_POINTS, "rising": move < CHANGE_POINTS, "new": move < CHANGE_POINTS}
        if wrong.get(row.get("change"), True):
            problems.append(f"recent complaint {row['theme']} is marked {row.get('change')} but moved {move:+.1f} points")
    trend = from_json_data(data)["trend"]
    if data["comeback"] != find_comeback(trend):
        problems.append("comeback does not match the trend table; run src/export.py")
    return problems

# Problems with one game's written summary, re-running the same checks used when it was generated
def check_written(data: dict) -> list[str]:
    written = data[WRITTEN_FIELD]
    if written.get("prompt_version") != PROMPT_VERSION:
        return [f"written summary is on prompt version {written.get('prompt_version')}, not {PROMPT_VERSION}"]
    if written.get("input_hash") != input_hash(data):
        return ["written summary is out of date (its facts changed); run src/written_summary.py"]
    facts, quotes = build_facts(data)
    raw = json.dumps({"tldr": written["tldr"], "details": written["details"]})
    _, errors = check_answer(raw, facts, quotes, data, big_change_line(data, facts))
    return [f"written summary: {error}" for error in errors]

# Problems with one game's event explanations, re-running the checks against the evidence lines saved with each
def check_reasons(data: dict) -> list[str]:
    events, problems = {event["start_label"]: event for event in events_of(data)}, []
    for record in data[REASONS_FIELD]:
        event = events.get(record.get("start"))
        where = f"event {record.get('start')}"
        if event is None:
            problems.append(f"{where}: explained, but no flagged event starts then")
        elif record.get("prompt_version") != REASONS_VERSION:
            problems.append(f"{where}: explanation is on prompt version {record.get('prompt_version')}, not {REASONS_VERSION}")
        elif record.get("input_hash") != facts_hash(event, data["name"]):
            problems.append(f"{where}: explanation is out of date (its facts changed); run src/event_reasons.py")
        elif any(record["lines"].get(key) != text for key, text in event_facts(event, data["name"]).items()):
            problems.append(f"{where}: saved fact lines do not match the events table")
        else:
            problems += [f"{where}: {error}" for error in check_reason(record, record["lines"])]
    return problems

# Every problem in site_data/, plus games that have no written summary yet
def check_all() -> tuple[list[str], list[str]]:
    problems, unwritten = [], []
    game_files = {int(path.stem): path for path in SITE_DATA.glob("*.json") if path.stem.isdigit()}
    index_ids = {entry["appid"] for entry in json.loads((SITE_DATA / "index.json").read_text())}
    problems += [f"{appid}: in index.json but has no game file" for appid in sorted(index_ids - game_files.keys())]
    problems += [f"{appid}: has a game file but is missing from index.json" for appid in sorted(game_files.keys() - index_ids)]
    settings_path = SITE_DATA / "site.json"
    settings = json.loads(settings_path.read_text()) if settings_path.exists() else {}
    if not settings:
        problems.append("site.json is missing")
    for appid, path in sorted(game_files.items()):
        data = json.loads(path.read_text())
        game_problems = check_fields(data)
        fields_ok = not game_problems
        if fields_ok and "comeback_gain" in settings:
            game_problems += check_changes(data)
        if fields_ok and data.get(WRITTEN_FIELD):
            game_problems += check_written(data)
        elif fields_ok:
            unwritten.append(f"{appid} ({data['name']})")
        if fields_ok and data.get(REASONS_FIELD):
            game_problems += check_reasons(data)
        problems += [f"{appid} ({data.get('name')}): {problem}" for problem in game_problems]
    return problems, unwritten

# Print the results and fail (exit 1) when anything is wrong
def main() -> None:
    problems, unwritten = check_all()
    if unwritten:
        print(f"Note: {len(unwritten)} games have no written summary yet: {', '.join(unwritten)}")
    if problems:
        print(f"{len(problems)} problems in site_data/:")
        print("\n".join(f"- {problem}" for problem in problems))
        sys.exit(1)
    games = len(list(SITE_DATA.glob("[0-9]*.json")))
    print(f"site_data/ looks good: {games} games checked")

if __name__ == "__main__":
    main()
