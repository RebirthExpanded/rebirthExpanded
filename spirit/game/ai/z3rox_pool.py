"""This server's card pool as the Z3rox agent sees it (cabt CardData / Attack).

The agent knows cards by the competition engine's card and attack ids: its
tables (out/*.npy) are rows indexed by them. pool_map.json, built by
spirit/tools/build_z3rox_pool.py, gives every card definition here an id:

- a card that is in the competition pool keeps its competition id, so the
  agent reads the tables it was trained with;
- any other card gets a new id after the competition's (1268+), with a text
  embedding built the same way (its effect "atom" features stay zero: they
  cannot be rebuilt);
- reprints share one id: the model only sees what a card does.

Attacks the same way, by the ability_id of our Attack. The CardData fields
themselves (type, HP, weakness, cost ...) are read from our definitions at
start-up, so they always match the cards the server plays.
"""
from __future__ import annotations

import json
import logging
import os
import re
from typing import Any, Dict, List, Optional, Tuple

from spirit.game.attributes import AttrID, CardType as OurCardType, PokemonStage, PokemonTypes, TrainerType
from spirit.game.data_utils import CARD_DEFS_BY_GUID, Attack as OurAttack, Ability, def_for

HERE = os.path.dirname(os.path.abspath(__file__))
POOL_MAP = os.path.join(HERE, "z3rox", "pool_map.json")

# Our PokemonTypes -> cabt EnergyType (cabt has no Fairy: SV-era engine).
_ENERGY = {
    PokemonTypes.COLORLESS: 0, PokemonTypes.GRASS: 1, PokemonTypes.FIRE: 2, PokemonTypes.WATER: 3,
    PokemonTypes.LIGHTNING: 4, PokemonTypes.PSYCHIC: 5, PokemonTypes.FIGHTING: 6,
    PokemonTypes.DARKNESS: 7, PokemonTypes.METAL: 8, PokemonTypes.DRAGON: 9, PokemonTypes.FAIRY: 5,
}


def energy_type(value) -> int:
    try:
        return _ENERGY.get(PokemonTypes(int(value)), 0)
    except (ValueError, TypeError):
        return 0


def _attr(definition, attr: AttrID, default=None):
    spec = (definition.extra_attributes or {}).get(str(attr.value))
    if spec is None:
        spec = (definition.extra_attributes or {}).get(attr.value)
    if isinstance(spec, dict):
        return spec.get("value", default)
    return default if spec is None else spec


def _card_obj(definition):
    from spirit.game.scripts.cards import loader as card_loader
    if not getattr(_card_obj, "_index", None):
        _card_obj._index = {c.guid.lower(): c for c in card_loader.cards}
    return _card_obj._index.get(definition.guid.lower())


def card_attr(definition, attr: AttrID, default=None):
    card = _card_obj(definition)
    value = card.get_attribute_value(attr) if card is not None else None
    if value is None:
        value = _attr(definition, attr, default)
    if isinstance(value, str) and value[:1] in "[{":
        try:
            value = json.loads(value)   # some sets store list attributes as JSON text
        except ValueError:
            pass
    return value


def _int_list(value) -> List[int]:
    if value is None:
        return []
    if not isinstance(value, (list, tuple)):
        value = [value]
    out = []
    for v in value:
        try:
            out.append(int(v))
        except (TypeError, ValueError):
            continue
    return out


def attacks_of(definition) -> List[OurAttack]:
    return [a for a in (getattr(definition, "abilities", None) or []) if isinstance(a, OurAttack)]


def abilities_of(definition) -> List[Ability]:
    return [a for a in (getattr(definition, "abilities", None) or [])
            if isinstance(a, Ability) and not isinstance(a, OurAttack)]


def _norm(text) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()


def cost_list(attack: OurAttack) -> List[int]:
    out = []
    for ptype, n in sorted((getattr(attack, "cost", None) or {}).items(), key=lambda kv: int(kv[0])):
        out.extend([energy_type(ptype)] * int(n))
    return out


def attack_key(attack: OurAttack) -> Tuple:
    return (_norm(attack.title), tuple(sorted(cost_list(attack))), int(attack.damage or 0),
            str(getattr(attack, "damage_operator", "") or ""), _norm(attack.game_text))


def cabt_card_type(definition) -> int:
    ctype = card_attr(definition, AttrID.CARD_TYPE)
    if ctype == OurCardType.POKEMON.value or type(definition).__name__ == "PokemonCardDef":
        return 0
    if ctype == OurCardType.ENERGY.value or type(definition).__name__ == "EnergyCardDef":
        return 6 if getattr(definition, "is_special", False) or card_attr(definition, AttrID.IS_SPECIAL_ENERGY) else 5
    ttype = card_attr(definition, AttrID.TRAINER_TYPE)
    if ttype == TrainerType.SUPPORTER.value:
        return 3
    if ttype == TrainerType.STADIUM.value:
        return 4
    if ttype == TrainerType.POKEMON_TOOL.value:
        return 2
    return 1


def card_name(definition) -> str:
    """The card's English name. The Free_Energy basic Energy has no display name."""
    return _norm(getattr(definition, "display_name", None) or getattr(definition, "name", None))


def identity_key(definition) -> Tuple:
    """What makes two definitions the same card to the model."""
    kind = cabt_card_type(definition)
    name = card_name(definition)
    if kind != 0:
        return (kind, name)
    return (kind, name, int(card_attr(definition, AttrID.HP, 0) or 0),
            tuple((_norm(a.title), _norm(a.game_text)) for a in abilities_of(definition)),
            tuple(attack_key(a) for a in attacks_of(definition)))


def card_fields(definition) -> Dict[str, Any]:
    """cabt CardData fields (all but cardId and attacks) from our definition."""
    kind = cabt_card_type(definition)
    subs = set(definition.subtypes or [])
    types = _int_list(card_attr(definition, AttrID.POKEMON_TYPES))
    if kind == 5:  # basic energy: its type is what it provides
        etype = getattr(definition, "energy_type", None)
        types = _int_list(etype) or types
    weak = [t for t in _int_list(card_attr(definition, AttrID.WEAKNESS_TYPES)) if t >= 0]
    res = [t for t in _int_list(card_attr(definition, AttrID.RESISTANCE_TYPES)) if t >= 0]
    stage = card_attr(definition, AttrID.STAGE)
    evolves = card_attr(definition, AttrID.EVOLUTION_LOGIC_FROM)
    return {
        "name": card_name(definition),
        "cardType": kind,
        "retreatCost": int(card_attr(definition, AttrID.RETREAT_COST, 0) or 0) if kind == 0 else 0,
        "hp": int(card_attr(definition, AttrID.HP, 0) or 0) if kind == 0 else 0,
        "weakness": energy_type(weak[0]) if weak else None,
        "resistance": energy_type(res[0]) if res else None,
        "energyType": energy_type(types[0]) if types else 0,
        "basic": kind == 0 and stage == PokemonStage.BASIC.value,
        "stage1": kind == 0 and stage == PokemonStage.STAGE1.value,
        "stage2": kind == 0 and stage == PokemonStage.STAGE2.value,
        "ex": "ex" in subs,
        "megaEx": "SV_Mega" in subs,
        "tera": "Tera" in subs,
        "aceSpec": "ACE SPEC" in subs,
        "evolvesFrom": str(evolves) if evolves else None,
        "skills": [{"name": _norm(a.title), "text": _norm(a.game_text)} for a in abilities_of(definition)],
    }


def attack_fields(attack: OurAttack) -> Dict[str, Any]:
    return {"name": _norm(attack.title), "text": _norm(attack.game_text),
            "damage": int(attack.damage or 0), "energies": cost_list(attack)}


# ----------------------------------------------------------------------
# Runtime: the mapping and the registered pool
# ----------------------------------------------------------------------

class Pool:
    """guid <-> card id and ability_id <-> attack id for the running server."""

    def __init__(self, mapping: Dict[str, Any]):
        self.card_id: Dict[str, int] = {g.lower(): int(c) for g, c in mapping["cards"].items()}
        self.attack_id: Dict[str, int] = {a: int(i) for a, i in mapping["attacks"].items()}
        self.unknown_card = int(mapping.get("unknown_card", 0))

    def cid(self, archetype_id: Optional[str]) -> int:
        """The agent's id for a card; 0 (no table row) for one the map lacks."""
        return self.card_id.get((archetype_id or "").lower(), self.unknown_card)

    def aid(self, attack: OurAttack) -> int:
        return self.attack_id.get(getattr(attack, "ability_id", "") or "", 0)


def load_mapping() -> Dict[str, Any]:
    with open(POOL_MAP, encoding="utf-8") as f:
        return json.load(f)


def register(api) -> Pool:
    """Builds CardData / Attack for every id in the map from our definitions
    and registers them in the agent's cg.api."""
    mapping = load_mapping()
    pool = Pool(mapping)
    by_cid: Dict[int, Any] = {}
    for guid, cid in pool.card_id.items():
        definition = CARD_DEFS_BY_GUID.get(guid)
        if definition is not None and cid not in by_cid:
            by_cid[cid] = definition
    attacks: Dict[int, OurAttack] = {}
    from spirit.game.data_utils import ABILITIES_BY_ID
    for ability_id, aid in pool.attack_id.items():
        attack = ABILITIES_BY_ID.get(ability_id)
        if isinstance(attack, OurAttack) and aid not in attacks:
            attacks[aid] = attack
    card_data = []
    for cid, definition in sorted(by_cid.items()):
        f = card_fields(definition)
        card_data.append(api.CardData(
            cardId=cid, name=f["name"], cardType=api.CardType(f["cardType"]),
            retreatCost=f["retreatCost"], hp=f["hp"],
            weakness=None if f["weakness"] is None else api.EnergyType(f["weakness"]),
            resistance=None if f["resistance"] is None else api.EnergyType(f["resistance"]),
            energyType=api.EnergyType(f["energyType"]), basic=f["basic"], stage1=f["stage1"],
            stage2=f["stage2"], ex=f["ex"], megaEx=f["megaEx"], tera=f["tera"], aceSpec=f["aceSpec"],
            evolvesFrom=f["evolvesFrom"],
            skills=[api.Skill(name=s["name"], text=s["text"]) for s in f["skills"]],
            attacks=[pool.aid(a) for a in attacks_of(definition) if pool.aid(a)]))
    attack_data = [api.Attack(attackId=aid, **{**attack_fields(a),
                                               "energies": [api.EnergyType(e) for e in cost_list(a)]})
                   for aid, a in sorted(attacks.items())]
    api.register_card_data(card_data, attack_data)
    logging.info(f"[Z3rox] card pool registered: {len(card_data)} cards, {len(attack_data)} attacks")
    return pool
