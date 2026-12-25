import json
import sys
from fetch import cache_paths
from games import GAMES
from summarize import find_comeback, find_flagged_events, monthly_trend

# Well-known controversies the rule must keep flagging as negative surges, as (app ID, month)
KNOWN_SURGES = [
    (553850, "2024-05"),  # Helldivers 2: PlayStation Network account made mandatory
    (730, "2018-12"),     # CS:GO: went free-to-play, angering paying players
    (730, "2023-10"),     # CS2: replaced CS:GO, which players could no longer launch
    (271590, "2017-06"),  # GTA V: Take-Two shut down the OpenIV modding tool
    (289070, "2019-02"),  # Civilization VI: new EULA allowing wide personal data collection
    (949230, "2024-12"),  # Cities: Skylines II: free weekend players hit crashes and poor performance
]

# Games the comeback rule must find, and ones it must not
KNOWN_COMEBACKS = {
    275850: True,    # No Man's Sky: empty launch, years of free updates
    1091500: True,   # Cyberpunk 2077: buggy launch, then 2.0 and Phantom Liberty
    1888930: True,   # The Last of Us Part I: broken PC port, patched
    289070: True,    # Civilization VI: long slump, recovered
    1151340: False,  # Fallout 76: its Steam score never climbed
    1716740: False,  # Starfield: still well below its launch
    2669320: False,  # EA SPORTS FC 25: only a few fans still review it
    620: False,      # Portal 2: never had a low
}

# Flag each known month from the cached totals and report any the rule misses
def main() -> int:
    missed = 0
    for appid, month in KNOWN_SURGES:
        meta = json.loads(cache_paths(appid)[1].read_text())
        flagged = find_flagged_events(monthly_trend(meta))
        hit = flagged[(flagged["label"] == month) & (flagged["kind"] == "Negative surge")]
        missed += hit.empty
        print(f"{'ok  ' if not hit.empty else 'MISS'} {GAMES[appid]} {month}")
    print(f"\n{len(KNOWN_SURGES) - missed} of {len(KNOWN_SURGES)} known negative surges flagged")

    wrong = 0
    for appid, expected in KNOWN_COMEBACKS.items():
        found = find_comeback(monthly_trend(json.loads(cache_paths(appid)[1].read_text())))
        wrong += bool(found) != expected
        detail = f"{found['low_pct']:.0f}% to {found['now_pct']:.0f}%, up since {found['since']}" if found else "no comeback"
        print(f"{'ok  ' if bool(found) == expected else 'WRONG'} {GAMES[appid]}: {detail}")
    print(f"\n{len(KNOWN_COMEBACKS) - wrong} of {len(KNOWN_COMEBACKS)} known comeback checks right")
    return 1 if missed or wrong else 0

# Entry point
if __name__ == "__main__":
    sys.exit(main())
