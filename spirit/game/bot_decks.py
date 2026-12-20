"""The bot's decks, each with the brain that plays it. Both are played by the
Z3rox agent (7th place, Kaggle PTCG AI Battle Challenge), each with the
checkpoint trained for its list:

- alakazam: Alakazam / Dudunsparce, the list of the Alakazam agent of the
  same league (upstream exploiter_alakazam_nightmine_v5).
- slowking: Slowking / Mega Kangaskhan ex, the list of the Slowking agent of
  the same league (upstream exploiter_slowking_v3).
- z3rox: Dragapult ex / Blaziken ex, the list of the Kaggle submission. Four
  cards use another print than the agent's list (Rare Candy, Ultra Ball,
  Judge, Boss's Orders): the agent sees a card by what it does, not by its
  print.

Each list resolves to the agent's own 60 card ids (deck_<name>.csv in
spirit/game/ai/z3rox for the league agents).

A player whose deck is Standard-legal meets only the bot decks that are
Standard-legal too (available(standard_only=True)); legality is the server's
own deck validation, so a list that rotates out stops being offered there by
itself.

Without PyTorch / numpy the agent cannot run; the decks are still offered and
every decision gets the classic bot's answer (Z3roxBrain's fallback).
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Callable, Dict, List

# spirit/game/ai/z3rox/deck_alakazam.csv in our prints
ALAKAZAM_AI_DECKLIST = """
* 4 Abra MEG 54
* 4 Kadabra MEG 55
* 3 Alakazam MEG 56
* 3 Dunsparce JTG 120
* 2 Dudunsparce TEF 129
* 1 Genesect SFA 40
* 1 Shaymin DRI 10
* 4 Dawn PFL 87
* 4 Hilda WHT 84
* 2 Boss's Orders MEG 114
* 1 Lana's Aid TWM 155
* 1 Xerosic's Machinations SFA 64
* 4 Buddy-Buddy Poffin TEF 144
* 4 Poké Pad POR 81
* 3 Rare Candy MEG 125
* 3 Enhanced Hammer TWM 148
* 2 Sacred Ash DRI 168
* 1 Lucky Helmet TWM 158
* 2 Handheld Fan TWM 150
* 4 Nighttime Mine ASC 197
* 4 Telepathic Psychic Energy POR 88
* 2 Psychic Energy Energy 5
* 1 Enriching Energy SSP 191
"""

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

    def is_standard(self) -> bool:
        return is_standard_deck(self.deck_data())


def is_standard_deck(deck_data: dict) -> bool:
    """Whether a deck passes the server's deck validation for Standard."""
    from spirit.game.attributes import DeckFormat
    from spirit.game.rules import DeckValidator
    rows = DeckValidator(deck_data).validate([DeckFormat.STANDARD.value])
    return bool(rows) and bool(rows[0]["valid"])

# spirit/game/ai/z3rox/deck_slowking.csv in our prints
SLOWKING_AI_DECKLIST = """
* 4 Slowpoke SCR 57
* 4 Slowking SCR 58
* 3 Mega Kangaskhan ex MEG 104
* 2 Latias ex SSP 76
* 2 Kyurem SFA 47
* 2 Smoochum SSP 75
* 1 Fezandipiti ex SFA 38
* 1 Annihilape SSP 100
* 1 Conkeldurr TWM 105
* 1 Meowth ex POR 62
* 4 Ciphermaniac's Codebreaking TEF 145
* 4 Lillie's Determination MEG 119
* 1 Colress's Tenacity SFA 57
* 1 Hilda WHT 84
* 4 Ultra Ball MEG 131
* 4 Night Stretcher SFA 61
* 4 Poké Pad POR 81
* 3 Wondrous Patch PFL 94
* 1 Prime Catcher TEF 157
* 1 Switch MEG 130
* 4 Academy at Night SFA 54
* 4 Telepathic Psychic Energy POR 88
* 4 Psychic Energy Energy 5
"""


def _z3rox_brain(model: str) -> Callable[[], object]:
    def make():
        from spirit.game.ai.z3rox_brain import Z3roxBrain
        return Z3roxBrain(model)
    return make


def _z3rox_available() -> bool:
    """The agent needs PyTorch and numpy."""
    try:
        import numpy  # noqa: F401
        import torch  # noqa: F401
        return True
    except Exception as e:
        logging.warning(f"[BotDecks] Z3rox agent unavailable, the bot plays its fallback: {e}")
        return False


def _registry() -> Dict[str, BotDeck]:
    return {
        "alakazam": BotDeck("alakazam", "Alakazam", ALAKAZAM_AI_DECKLIST, _z3rox_brain("alakazam"),
                            available=_z3rox_available),
        "slowking": BotDeck("slowking", "Slowking", SLOWKING_AI_DECKLIST, _z3rox_brain("slowking"),
                            available=_z3rox_available),
        "z3rox": BotDeck("z3rox", "Dragapult Blaziken", Z3ROX_DECKLIST, _z3rox_brain("dragapult"),
                         available=_z3rox_available),
    }


def get(key: str) -> BotDeck:
    return _registry()[key]


def available(standard_only: bool = False) -> List[BotDeck]:
    """The decks a bot match draws from: those whose brain can run, or all of
    them when none can (they then play on the fallback). With standard_only,
    only the Standard-legal ones -- unless there is none, then all of them."""
    decks = list(_registry().values())
    decks = [d for d in decks if d.available()] or decks
    if standard_only:
        standard = [d for d in decks if d.is_standard()]
        if standard:
            return standard
        logging.warning("[BotDecks] no Standard-legal bot deck; drawing from all of them")
    return decks
