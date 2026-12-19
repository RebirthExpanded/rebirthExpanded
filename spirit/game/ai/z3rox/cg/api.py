"""cabt API surface (enums, observation classes, card data), rewritten from the
public reference at https://matsuoinstitute.github.io/cabt/api.html.

The integer values of the enums are the documented ones: the agent feeds them
to its network, so they must match the engine it was trained on exactly.

Differences from the real engine:
- all_card_data() / all_attack() return what register_card_data() was given
  (this server's own pool, with the competition card ids where a card is in
  the competition pool -- see spirit.game.ai.z3rox_bot).
- search_begin / search_step / search_end are not available: there is no
  engine to search with. They raise SearchUnavailable.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import IntEnum
from typing import Any, List, Optional


# ----------------------------------------------------------------------
# Enums (values from the cabt API reference)
# ----------------------------------------------------------------------

class AreaType(IntEnum):
    DECK = 1
    HAND = 2
    DISCARD = 3
    ACTIVE = 4
    BENCH = 5
    PRIZE = 6
    STADIUM = 7
    ENERGY = 8
    TOOL = 9
    PRE_EVOLUTION = 10
    PLAYER = 11
    LOOKING = 12


class EnergyType(IntEnum):
    COLORLESS = 0
    GRASS = 1
    FIRE = 2
    WATER = 3
    LIGHTNING = 4
    PSYCHIC = 5
    FIGHTING = 6
    DARKNESS = 7
    METAL = 8
    DRAGON = 9
    RAINBOW = 10
    TEAM_ROCKET = 11


class CardType(IntEnum):
    POKEMON = 0
    ITEM = 1
    TOOL = 2
    SUPPORTER = 3
    STADIUM = 4
    BASIC_ENERGY = 5
    SPECIAL_ENERGY = 6


class SpecialConditionType(IntEnum):
    POISON = 0
    BURN = 1
    SLEEP = 2
    PARALYZE = 3
    CONFUSE = 4


class SelectType(IntEnum):
    MAIN = 0
    CARD = 1
    ATTACHED_CARD = 2
    CARD_OR_ATTACHED_CARD = 3
    ENERGY = 4
    SKILL = 5
    ATTACK = 6
    EVOLVE = 7
    COUNT = 8
    YES_NO = 9
    SPECIAL_CONDITION = 10


class SelectContext(IntEnum):
    MAIN = 0
    SETUP_ACTIVE_POKEMON = 1
    SETUP_BENCH_POKEMON = 2
    SWITCH = 3
    TO_ACTIVE = 4
    TO_BENCH = 5
    TO_FIELD = 6
    TO_HAND = 7
    DISCARD = 8
    TO_DECK = 9
    TO_DECK_BOTTOM = 10
    TO_PRIZE = 11
    NOT_MOVE = 12
    DAMAGE_COUNTER = 13
    DAMAGE_COUNTER_ANY = 14
    DAMAGE = 15
    REMOVE_DAMAGE_COUNTER = 16
    HEAL = 17
    EVOLVES_FROM = 18
    EVOLVES_TO = 19
    DEVOLVE = 20
    ATTACH_FROM = 21
    ATTACH_TO = 22
    DETACH_FROM = 23
    LOOK = 24
    EFFECT_TARGET = 25
    DISCARD_ENERGY_CARD = 26
    DISCARD_TOOL_CARD = 27
    SWITCH_ENERGY_CARD = 28
    DISCARD_CARD_OR_ATTACHED_CARD = 29
    DISCARD_ENERGY = 30
    TO_HAND_ENERGY = 31
    TO_DECK_ENERGY = 32
    SWITCH_ENERGY = 33
    SKILL_ORDER = 34
    ATTACK = 35
    DISABLE_ATTACK = 36
    EVOLVE = 37
    DRAW_COUNT = 38
    DAMAGE_COUNTER_COUNT = 39
    REMOVE_DAMAGE_COUNTER_COUNT = 40
    IS_FIRST = 41
    MULLIGAN = 42
    ACTIVATE = 43
    FIRST_EFFECT = 44
    MORE_DEVOLVE = 45
    COIN_HEAD = 46
    AFFECT_SPECIAL_CONDITION = 47
    RECOVER_SPECIAL_CONDITION = 48


class OptionType(IntEnum):
    NUMBER = 0
    YES = 1
    NO = 2
    CARD = 3
    TOOL_CARD = 4
    ENERGY_CARD = 5
    ENERGY = 6
    PLAY = 7
    ATTACH = 8
    EVOLVE = 9
    ABILITY = 10
    DISCARD = 11
    RETREAT = 12
    ATTACK = 13
    END = 14
    SKILL = 15
    SPECIAL_CONDITION = 16


class LogType(IntEnum):
    SHUFFLE = 0
    HAS_BASIC_POKEMON = 1
    TURN_START = 2
    TURN_END = 3
    DRAW = 4
    DRAW_REVERSE = 5
    MOVE_CARD = 6
    MOVE_CARD_REVERSE = 7
    SWITCH = 8
    CHANGE = 9
    PLAY = 10
    ATTACH = 11
    EVOLVE = 12
    DEVOLVE = 13
    MOVE_ATTACHED = 14
    ATTACK = 15
    HP_CHANGE = 16
    POISONED = 17
    BURNED = 18
    ASLEEP = 19
    PARALYZED = 20
    CONFUSED = 21
    COIN = 22
    RESULT = 23


# ----------------------------------------------------------------------
# Observation classes
# ----------------------------------------------------------------------

@dataclass
class Card:
    id: int
    serial: int
    playerIndex: int


@dataclass
class Pokemon:
    id: int
    serial: int
    hp: int
    maxHp: int
    appearThisTurn: bool
    energies: List[EnergyType] = field(default_factory=list)
    energyCards: List[Card] = field(default_factory=list)
    tools: List[Card] = field(default_factory=list)
    preEvolution: List[Card] = field(default_factory=list)


@dataclass
class PlayerState:
    active: List[Optional[Pokemon]]
    bench: List[Pokemon]
    benchMax: int
    deckCount: int
    discard: List[Card]
    prize: List[Optional[Card]]
    handCount: int
    hand: Optional[List[Card]]
    poisoned: bool = False
    burned: bool = False
    asleep: bool = False
    paralyzed: bool = False
    confused: bool = False


@dataclass
class State:
    turn: int
    turnActionCount: int
    yourIndex: int
    firstPlayer: int
    supporterPlayed: bool
    stadiumPlayed: bool
    energyAttached: bool
    retreated: bool
    result: int
    stadium: List[Card]
    looking: Optional[List[Optional[Card]]]
    players: List[PlayerState]


@dataclass
class Option:
    type: OptionType
    number: Optional[int] = None
    area: Optional[AreaType] = None
    index: Optional[int] = None
    playerIndex: Optional[int] = None
    toolIndex: Optional[int] = None
    energyIndex: Optional[int] = None
    count: Optional[int] = None
    inPlayArea: Optional[AreaType] = None
    inPlayIndex: Optional[int] = None
    attackId: Optional[int] = None
    cardId: Optional[int] = None
    serial: Optional[int] = None
    specialConditionType: Optional[SpecialConditionType] = None


@dataclass
class SelectData:
    type: SelectType
    context: SelectContext
    minCount: int
    maxCount: int
    remainDamageCounter: int
    remainEnergyCost: int
    option: List[Option]
    deck: Optional[List[Card]] = None
    contextCard: Optional[Card] = None
    effect: Optional[Card] = None


@dataclass
class Log:
    type: LogType
    playerIndex: Optional[int] = None
    hasBasicPokemon: Optional[bool] = None
    cardId: Optional[int] = None
    serial: Optional[int] = None
    fromArea: Optional[AreaType] = None
    toArea: Optional[AreaType] = None
    cardIdActive: Optional[int] = None
    serialActive: Optional[int] = None
    cardIdBench: Optional[int] = None
    serialBench: Optional[int] = None
    cardIdBefore: Optional[int] = None
    serialBefore: Optional[int] = None
    cardIdAfter: Optional[int] = None
    serialAfter: Optional[int] = None
    cardIdTarget: Optional[int] = None
    serialTarget: Optional[int] = None
    attackId: Optional[int] = None
    value: Optional[int] = None
    putDamageCounter: Optional[bool] = None
    isRecover: Optional[bool] = None
    head: Optional[bool] = None
    result: Optional[int] = None
    reason: Optional[int] = None


@dataclass
class Observation:
    select: Optional[SelectData]
    logs: List[Log]
    current: Optional[State]
    search_begin_input: Optional[str] = None


@dataclass
class Skill:
    name: str
    text: str


@dataclass
class CardData:
    cardId: int
    name: str
    cardType: CardType
    retreatCost: int
    hp: int
    weakness: Optional[EnergyType]
    resistance: Optional[EnergyType]
    energyType: EnergyType
    basic: bool
    stage1: bool
    stage2: bool
    ex: bool
    megaEx: bool
    tera: bool
    aceSpec: bool
    evolvesFrom: Optional[str]
    skills: List[Skill]
    attacks: List[int]


@dataclass
class Attack:
    attackId: int
    name: str
    text: str
    damage: int
    energies: List[EnergyType]


# ----------------------------------------------------------------------
# Card data (registered by the server)
# ----------------------------------------------------------------------

_CARDS: List[CardData] = []
_ATTACKS: List[Attack] = []


def register_card_data(cards: List[CardData], attacks: List[Attack]) -> None:
    """Server-side extension: the card pool the agent sees. Must run before
    the agent's modules are imported (they size their tables from it)."""
    _CARDS[:] = list(cards)
    _ATTACKS[:] = list(attacks)


def all_card_data() -> List[CardData]:
    return list(_CARDS)


def all_attack() -> List[Attack]:
    return list(_ATTACKS)


# ----------------------------------------------------------------------
# dict -> Observation
# ----------------------------------------------------------------------

def _enum(cls, value):
    return None if value is None else cls(int(value))


def _card(d) -> Optional[Card]:
    if d is None:
        return None
    if isinstance(d, Card):
        return d
    return Card(id=int(d["id"]), serial=int(d.get("serial", 0)), playerIndex=int(d.get("playerIndex", 0)))


def _cards(lst) -> List[Card]:
    return [_card(c) for c in (lst or [])]


def _pokemon(d) -> Optional[Pokemon]:
    if d is None:
        return None
    if isinstance(d, Pokemon):
        return d
    return Pokemon(
        id=int(d["id"]), serial=int(d.get("serial", 0)), hp=int(d.get("hp", 0)),
        maxHp=int(d.get("maxHp", 0)), appearThisTurn=bool(d.get("appearThisTurn", False)),
        energies=[EnergyType(int(e)) for e in (d.get("energies") or [])],
        energyCards=_cards(d.get("energyCards")), tools=_cards(d.get("tools")),
        preEvolution=_cards(d.get("preEvolution")))


def _player(d) -> PlayerState:
    hand = d.get("hand")
    return PlayerState(
        active=[_pokemon(p) for p in (d.get("active") or [])],
        bench=[_pokemon(p) for p in (d.get("bench") or [])],
        benchMax=int(d.get("benchMax", 5)), deckCount=int(d.get("deckCount", 0)),
        discard=_cards(d.get("discard")),
        prize=[_card(c) for c in (d.get("prize") or [])],
        handCount=int(d.get("handCount", 0)),
        hand=None if hand is None else _cards(hand),
        poisoned=bool(d.get("poisoned", False)), burned=bool(d.get("burned", False)),
        asleep=bool(d.get("asleep", False)), paralyzed=bool(d.get("paralyzed", False)),
        confused=bool(d.get("confused", False)))


def _state(d) -> Optional[State]:
    if d is None:
        return None
    looking = d.get("looking")
    return State(
        turn=int(d.get("turn", 0)), turnActionCount=int(d.get("turnActionCount", 0)),
        yourIndex=int(d.get("yourIndex", 0)), firstPlayer=int(d.get("firstPlayer", -1)),
        supporterPlayed=bool(d.get("supporterPlayed", False)),
        stadiumPlayed=bool(d.get("stadiumPlayed", False)),
        energyAttached=bool(d.get("energyAttached", False)),
        retreated=bool(d.get("retreated", False)), result=int(d.get("result", -1)),
        stadium=_cards(d.get("stadium")),
        looking=None if looking is None else [_card(c) for c in looking],
        players=[_player(p) for p in (d.get("players") or [])])


def _option(d) -> Option:
    return Option(
        type=OptionType(int(d["type"])), number=d.get("number"),
        area=_enum(AreaType, d.get("area")), index=d.get("index"),
        playerIndex=d.get("playerIndex"), toolIndex=d.get("toolIndex"),
        energyIndex=d.get("energyIndex"), count=d.get("count"),
        inPlayArea=_enum(AreaType, d.get("inPlayArea")), inPlayIndex=d.get("inPlayIndex"),
        attackId=d.get("attackId"), cardId=d.get("cardId"), serial=d.get("serial"),
        specialConditionType=_enum(SpecialConditionType, d.get("specialConditionType")))


def _select(d) -> Optional[SelectData]:
    if d is None:
        return None
    return SelectData(
        type=SelectType(int(d["type"])), context=SelectContext(int(d.get("context", 0))),
        minCount=int(d.get("minCount", 0)), maxCount=int(d.get("maxCount", 0)),
        remainDamageCounter=int(d.get("remainDamageCounter", 0)),
        remainEnergyCost=int(d.get("remainEnergyCost", 0)),
        option=[_option(o) for o in (d.get("option") or [])],
        deck=None if d.get("deck") is None else _cards(d.get("deck")),
        contextCard=_card(d.get("contextCard")), effect=_card(d.get("effect")))


_LOG_ENUMS = {"fromArea": AreaType, "toArea": AreaType}


def _log(d) -> Log:
    kw = {}
    for k, v in d.items():
        if k == "type":
            continue
        kw[k] = _enum(_LOG_ENUMS[k], v) if k in _LOG_ENUMS else v
    return Log(type=LogType(int(d["type"])), **kw)


def to_observation_class(obs: Any) -> Observation:
    """Converts an observation dict (the agent's argument) to an Observation."""
    if isinstance(obs, Observation):
        return obs
    return Observation(
        select=_select(obs.get("select")),
        logs=[_log(l) for l in (obs.get("logs") or [])],
        current=_state(obs.get("current")),
        search_begin_input=obs.get("search_begin_input"))


# ----------------------------------------------------------------------
# Search: not available (no engine)
# ----------------------------------------------------------------------

class SearchUnavailable(RuntimeError):
    pass


@dataclass
class SearchState:
    observation: Observation
    searchId: int


def search_begin(*args, **kwargs):
    raise SearchUnavailable("cabt search is not available on this server")


def search_step(*args, **kwargs):
    raise SearchUnavailable("cabt search is not available on this server")


def search_step_lazy(*args, **kwargs):
    raise SearchUnavailable("cabt search is not available on this server")


def search_end(*args, **kwargs):
    return None


def search_release(*args, **kwargs):
    return None
