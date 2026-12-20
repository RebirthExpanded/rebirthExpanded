"""Plays whole games between two AI players, headless (developer tool).

    python -m spirit.tools.bot_match --p1 alakazam --p2 z3rox --games 10

Each side is a bot deck from spirit.game.bot_decks (its decklist and brain),
or `rule`: the starter Alakazam list on the classic rule answers (the old bot,
kept here as a baseline only). Prints the winner and reason of every game,
the turn count, and any crash.
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import random
import sys
import time
import traceback
import uuid
import os

sys.path.insert(0, os.getcwd())


def _deck(key: str):
    from spirit.game import bot_decks
    if key == "rule":
        from spirit.game.session.ai_brain import DefaultBrain
        from spirit.game.starter_content import ALAKAZAM_DECKLIST
        return bot_decks.BotDeck("rule", "Alakazam", ALAKAZAM_DECKLIST, DefaultBrain)
    return bot_decks.get(key)


async def play_one(p1: str, p2: str, seed: int, timeout: float):
    from spirit.tools import effect_smoke as E
    from spirit.game.session.game_session import GameOver
    from spirit.game import bot_decks

    random.seed(seed)
    d1, d2 = _deck(p1), _deck(p2)
    pairing = {
        "is_solo": True,
        "players": {
            E.P1: {"client": None, "deck": d1.deck_data()},
            E.P2: {"client": None, "deck": d2.deck_data()},
        },
    }

    result = {}

    from spirit.game.session.game_session import GameSession

    class MatchSession(E.SmokeSession):
        # The live path (an AI's coin call is simulated), not the smoke guard.
        prompt_selection_message = GameSession.prompt_selection_message

        async def end_game(self, winner_id: str, reason: str):
            result["winner"] = winner_id
            result["reason"] = reason
            self.game_phase = E.GamePhase.GAME_OVER
            raise GameOver()

    session = MatchSession(f"match-{uuid.uuid4().hex[:8]}", pairing)
    session.players[E.P1].brain = d1.make_brain()
    session.players[E.P2].brain = d2.make_brain()
    for pid in (E.P1, E.P2):
        await session.players[pid].brain.on_game_start(session, pid)
    t0 = time.time()
    try:
        await asyncio.wait_for(session.run_gameplay_sequence(), timeout=timeout)
    except GameOver:
        pass
    except asyncio.TimeoutError:
        result["reason"] = f"timeout after {timeout}s"
    except Exception:
        result["crash"] = traceback.format_exc(limit=6)
    finally:
        session.cleanup()
    result["turns"] = session.turn_state.turn_number
    for pid, label in ((E.P1, p1), (E.P2, p2)):
        stats = getattr(session.players[pid].brain, "stats", None)
        if stats:
            result.setdefault("stats", {})[label] = dict(sorted(stats.items()))
    result["seconds"] = round(time.time() - t0, 1)
    side = {E.P1: f"p1({p1})", E.P2: f"p2({p2})"}
    result["winner"] = side.get(result.get("winner"), result.get("winner"))
    return result


async def main_async(args):
    from spirit.tools import effect_smoke as E
    E.card_loader.load_all()
    wins = {}
    for g in range(args.games):
        p1, p2 = (args.p1, args.p2) if g % 2 == 0 else (args.p2, args.p1)
        r = await play_one(p1, p2, args.seed + g, args.timeout)
        print(f"game {g + 1}: {p1} vs {p2} -> {r.get('winner')} ({r.get('reason')}) "
              f"turns={r['turns']} {r['seconds']}s", flush=True)
        if r.get("crash"):
            print(r["crash"], flush=True)
        for label, stats in (r.get("stats") or {}).items():
            print(f"   {label} decisions: {stats}", flush=True)
        w = r.get("winner") or "none"
        name = w.split("(")[-1].rstrip(")") if "(" in w else w
        wins[name] = wins.get(name, 0) + 1
    print("wins:", wins)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--p1", default="alakazam")
    p.add_argument("--p2", default="z3rox")
    p.add_argument("--games", type=int, default=2)
    p.add_argument("--seed", type=int, default=1)
    p.add_argument("--timeout", type=float, default=900.0)
    p.add_argument("-v", action="store_true")
    args = p.parse_args()
    logging.basicConfig(level=logging.INFO if args.v else logging.CRITICAL,
                        format="%(levelname)s %(message)s")
    asyncio.run(main_async(args))


if __name__ == "__main__":
    main()
