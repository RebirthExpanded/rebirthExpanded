"""The bot's decks, each with the brain that plays it.

- alakazam: the starter Alakazam list, played by the classic rule bot.
- z3rox: the Dragapult ex / Blaziken ex list of the Z3rox agent (7th place,
  Kaggle PTCG AI Battle Challenge), played by that agent. Four cards use
  another print than the agent's list (Rare Candy, Ultra Ball, Judge, Boss's
  Orders): the agent sees a card by what it does, not by its print.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Callable, Dict, List

Z3ROX_DECKLIST = """
* 4 Dreepy TWM 128
* 4 Drakloak TWM 129
* 2 Dragapult ex TWM 130
* 2 Torchic DRI 40
* 1 Combusken DRI 41
* 2 Blaziken ex JTG 24
* 2 Munkidori TWM 95
* 1 Chi-Yu TWM 39
* 1 Shaymin DRI 10
* 1 Budew PRE 4
* 1 Fezandipiti ex SFA 38
* 1 Lillie's Clefairy ex JTG 56
* 1 Meowth ex POR 62
* 4 Buddy-Buddy Poffin TEF 144
* 4 Ultra Ball MEG 131
* 3 Poke Pad POR 81
* 2 Rare Candy MEG 125
* 2 Night Stretcher SFA 61
* 1 Unfair Stamp TWM 165
* 4 Lillie's Determination MEG 119
* 3 Boss's Orders MEG 114
* 2 Crispin SCR 133
* 1 Judge DRI 167
* 1 Dawn PFL 87
* 1 Area Zero Underdepths SCR 131
* 1 Team Rocket's Watchtower DRI 180
* 3 Fire Energy Energy 2
* 3 Psychic Energy Energy 5
* 2 Darkness Energy Energy 7
"""


@dataclass
class BotDeck:
    key: str
    name: str
    decklist: str
    brain_factory: Callable[[], object]
    available: Callable[[], bool] = lambda: True

    def deck_data(self) -> dict:
        from spirit.game.starter_content import build_deck_data
        return build_deck_data(self.name, self.decklist)

    def make_brain(self):
        return self.brain_factory()


def _default_brain():
    from spirit.game.session.ai_brain import DefaultBrain
    return DefaultBrain()


def _z3rox_brain():
    from spirit.game.ai.z3rox_brain import Z3roxBrain
    return Z3roxBrain()


def _z3rox_available() -> bool:
    """The agent needs PyTorch and numpy; without them the deck is not offered."""
    try:
        import numpy  # noqa: F401
        import torch  # noqa: F401
        return True
    except Exception as e:
        logging.warning(f"[BotDecks] Z3rox bot unavailable: {e}")
        return False


def _registry() -> Dict[str, BotDeck]:
    from spirit.game.starter_content import ALAKAZAM_DECKLIST
    return {
        "alakazam": BotDeck("alakazam", "Alakazam", ALAKAZAM_DECKLIST, _default_brain),
        "z3rox": BotDeck("z3rox", "Dragapult Blaziken", Z3ROX_DECKLIST, _z3rox_brain,
                         available=_z3rox_available),
    }


def get(key: str) -> BotDeck:
    return _registry()[key]


def available() -> List[BotDeck]:
    return [d for d in _registry().values() if d.available()]
