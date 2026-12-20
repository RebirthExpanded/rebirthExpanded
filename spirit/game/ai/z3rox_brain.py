"""Z3roxBrain: the Z3rox agent playing an AIPlayer's decisions.

Each decision the session asks of the bot is turned into a cabt observation
(spirit/game/ai/z3rox/cg/api.py documents the format) -- the board as the bot
may see it plus a `select` listing the options -- and the agent's chosen
option indices are turned back into this server's answer:

- main phase: PLAY / ATTACH / EVOLVE / ABILITY / RETREAT / ATTACK / END
  options built from compute_legal_actions (a retreat and a trainer with play
  targets ask follow-up selects, as the engine would);
- card / Pokemon picks, yes-no and number buttons, energy payments, damage
  counters, the new Active, setup placement.

A decision the translation does not cover (a menu of named effects, a pick
from the Lost Zone ...) gets the classic bot's answer (`default`). So does any
decision whose translation fails: the bot never stalls on the agent.

Hidden information stays hidden: the opponent's hand, face-down Prize cards
and face-down Pokemon are not shown to the agent.
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
import threading
from typing import Any, Dict, List, Optional, Tuple

from spirit.game.attributes import AttrID, CLIENT_SPECIAL_CONDITION_NAMES, SpecialConditions, TrainerType
from spirit.game.data_utils import ABILITIES_BY_ID
from spirit.game.models.board import EnergyEntity, PokemonEntity, is_stacked_pokemon
from spirit.game.session.ai_brain import DefaultBrain
from spirit.game.session.constants import PROMPT_NO, PROMPT_YES, SelectionKind
from spirit.game.session.legal_actions import (
    ACTION_ATTACH_TOOL, ACTION_EVOLVE, ACTION_PLAY_ENERGY, ACTION_PLAY_POKEMON, ACTION_PLAY_STADIUM,
    ACTION_RETREAT, ACTION_USE_ABILITY, ACTION_USE_ATTACK, ACTION_USE_TRAINER, energy_provided_count,
)
from spirit.game.session.passives import (
    effective_bench_capacity, effective_max_hp, effective_retreat_cost, energy_provided_options,
)

# cabt enum values (cg/api.py)
A_DECK, A_HAND, A_DISCARD, A_ACTIVE, A_BENCH, A_PRIZE, A_STADIUM, A_LOOKING = 1, 2, 3, 4, 5, 6, 7, 12
ST_MAIN, ST_CARD, ST_ATTACHED, ST_ENERGY, ST_COUNT, ST_YES_NO = 0, 1, 2, 4, 8, 9
O_NUMBER, O_YES, O_NO, O_CARD, O_TOOL_CARD, O_ENERGY_CARD, O_ENERGY = 0, 1, 2, 3, 4, 5, 6
O_PLAY, O_ATTACH, O_EVOLVE, O_ABILITY, O_RETREAT, O_ATTACK, O_END = 7, 8, 9, 10, 12, 13, 14
RAINBOW = 10
C = {  # SelectContext
    "MAIN": 0, "SETUP_ACTIVE": 1, "SETUP_BENCH": 2, "SWITCH": 3, "TO_ACTIVE": 4, "TO_BENCH": 5,
    "TO_FIELD": 6, "TO_HAND": 7, "DISCARD": 8, "TO_DECK": 9, "TO_DECK_BOTTOM": 10, "TO_PRIZE": 11,
    "NOT_MOVE": 12, "DAMAGE_COUNTER": 13, "DAMAGE_COUNTER_ANY": 14, "DAMAGE": 15,
    "REMOVE_DAMAGE_COUNTER": 16, "HEAL": 17, "EVOLVES_FROM": 18, "EVOLVES_TO": 19, "DEVOLVE": 20,
    "ATTACH_FROM": 21, "ATTACH_TO": 22, "DETACH_FROM": 23, "LOOK": 24, "EFFECT_TARGET": 25,
    "DISCARD_ENERGY_CARD": 26, "DISCARD_TOOL_CARD": 27, "SWITCH_ENERGY_CARD": 28,
    "DISCARD_ENERGY": 30, "ATTACK": 35, "DRAW_COUNT": 38, "DAMAGE_COUNTER_COUNT": 39,
    "IS_FIRST": 41, "MULLIGAN": 42, "ACTIVATE": 43, "COIN_HEAD": 46,
}
_CONDITION_FLAG = {
    CLIENT_SPECIAL_CONDITION_NAMES[SpecialConditions.POISONED]: "poisoned",
    CLIENT_SPECIAL_CONDITION_NAMES[SpecialConditions.BURNED]: "burned",
    CLIENT_SPECIAL_CONDITION_NAMES[SpecialConditions.ASLEEP]: "asleep",
    CLIENT_SPECIAL_CONDITION_NAMES[SpecialConditions.PARALYZED]: "paralyzed",
    CLIENT_SPECIAL_CONDITION_NAMES[SpecialConditions.CONFUSED]: "confused",
}
_TOOL = TrainerType.POKEMON_TOOL.value

_init_lock = threading.Lock()
_pool = None


def _init_agent(model: str):
    """Registers the card pool (once per process) and loads checkpoint `model`
    (once per checkpoint)."""
    global _pool
    from spirit.game.ai.z3rox import runtime
    with _init_lock:
        if _pool is None:
            from spirit.game.ai import z3rox_pool
            _pool = z3rox_pool.register(runtime.api())
    runtime.load(model)
    return _pool


def _context_from_prompt(prompt: str, zone: str, opponent: bool) -> int:
    """The SelectContext a pick most likely is, from its prompt and where the cards are."""
    p = (prompt or "").lower()
    if "damage counter" in p:
        return C["DAMAGE_COUNTER"] if "remove" not in p else C["REMOVE_DAMAGE_COUNTER"]
    if "heal" in p:
        return C["HEAL"]
    if "bottom of" in p:
        return C["TO_DECK_BOTTOM"]
    if "shuffle" in p and "deck" in p or "into your deck" in p or "into their deck" in p:
        return C["TO_DECK"]
    if "discard" in p:
        return C["DISCARD"]
    if "attach" in p:
        return C["ATTACH_TO"] if zone in ("activePokemonArea", "bench") else C["ATTACH_FROM"]
    if "evolve" in p:
        return C["EVOLVES_FROM"] if zone in ("activePokemonArea", "bench") else C["EVOLVES_TO"]
    if "new active" in p or "to be your active" in p:
        return C["TO_ACTIVE"]
    if "switch" in p or (opponent and zone == "bench"):
        return C["SWITCH"]
    if "bench" in p:
        return C["TO_BENCH"]
    if "damage" in p:
        return C["DAMAGE"]
    if "hand" in p or zone in ("deck", "discard"):
        return C["TO_HAND"]
    return C["EFFECT_TARGET"]


class Z3roxBrain(DefaultBrain):
    """`model`: which checkpoint plays (runtime.MODELS), the one trained for
    the deck this brain is given."""
    name = "z3rox"

    def __init__(self, model: str = "dragapult"):
        self.model = model
        self.agent = None
        self.pool = None
        self.player_id: Optional[str] = None
        self.serials: Dict[str, int] = {}
        self._prev_zone: Dict[int, Tuple[int, int, int]] = {}
        self._prev_turn = 0
        self._turn_actions = 0
        self._action_turn = -1
        # decision counts for diagnostics: "<select kind>:<chosen option kind>"
        self.stats: Dict[str, int] = {}

    def _count(self, key: str) -> None:
        self.stats[key] = self.stats.get(key, 0) + 1

    # ------------------------------------------------------------------
    # set-up
    # ------------------------------------------------------------------

    async def _ensure(self, session, player_id: str) -> bool:
        if self.agent is not None:
            return True
        try:
            loop = asyncio.get_running_loop()
            self.pool = await loop.run_in_executor(None, _init_agent, self.model)
            from spirit.game.ai.z3rox.runtime import ZAgent
            guids = (session.players[player_id].deck_data or {}).get("piles", {}).get("deck") \
                if isinstance(getattr(session.players[player_id], "deck_data", None), dict) else None
            deck = [self.pool.cid(g) for g in (guids or [])]
            if len(deck) != 60:
                deck = self._deck_from_board(session, player_id)
            self.agent = ZAgent(deck, self.model)
            self.player_id = player_id
            return True
        except Exception:
            logging.exception("[Z3rox] could not start the agent; this game uses the rule bot")
            self.agent = False
            return False

    def _deck_from_board(self, session, player_id: str) -> List[int]:
        board = session.board_state
        cards = []
        for area in ("deck", "hand", "discard", "prizePile", "bench", "activePokemonArea"):
            a = board.find_player_area(player_id, area)
            stack = list(a.children) if a else []
            while stack:
                e = stack.pop()
                cards.append(self.pool.cid(e.archetype_id))
                stack.extend(getattr(e, "children", []) or [])
        return (cards + [0] * 60)[:60]

    async def on_game_start(self, session, player_id: str) -> None:
        await self._ensure(session, player_id)

    # ------------------------------------------------------------------
    # observation
    # ------------------------------------------------------------------

    def _serial(self, entity) -> int:
        eid = entity.entity_id
        if eid not in self.serials:
            self.serials[eid] = len(self.serials) + 1
        return self.serials[eid]

    def _order(self, session) -> List[str]:
        return list(session.players.keys())

    def _card(self, entity, player_index: int) -> Dict[str, Any]:
        return {"id": self.pool.cid(entity.archetype_id), "serial": self._serial(entity),
                "playerIndex": player_index}

    def _energy_units(self, board, energy) -> List[int]:
        from spirit.game.ai.z3rox_pool import energy_type
        options = energy_provided_options(board, energy) or [[]]
        if len(options) == 1:
            return [energy_type(t) for t in options[0]] or [0]
        return [RAINBOW] * max(1, max(len(o) for o in options))

    def _pokemon(self, session, pokemon, pi: int) -> Dict[str, Any]:
        board = session.board_state
        energies = board.attached_energies(pokemon)
        tools = [c for c in pokemon.children
                 if c.get_attribute(AttrID.TRAINER_TYPE) == _TOOL or getattr(c, "acts_as_tool", False)]
        pre = [c for c in pokemon.children if is_stacked_pokemon(c)]
        units = []
        for e in energies:
            units.extend(self._energy_units(board, e))
        entered = session.turn_state.entered_play_turn.get(pokemon.entity_id)
        return {
            "id": self.pool.cid(pokemon.archetype_id), "serial": self._serial(pokemon),
            "hp": int(pokemon.get_attribute(AttrID.HP, 0) or 0),
            "maxHp": int(effective_max_hp(board, pokemon) or 0),
            "appearThisTurn": entered == session.turn_state.turn_number,
            "energies": units,
            "energyCards": [self._card(e, pi) for e in energies],
            "tools": [self._card(t, pi) for t in tools],
            "preEvolution": [self._card(p, pi) for p in pre],
        }

    def _player(self, session, pid: str, pi: int) -> Dict[str, Any]:
        board = session.board_state
        me = pid == self.player_id

        def area(name):
            a = board.find_player_area(pid, name)
            return list(a.children) if a else []

        active = [p for p in area("activePokemonArea") if isinstance(p, PokemonEntity)]
        bench = [p for p in area("bench") if isinstance(p, PokemonEntity)]
        visible = lambda e: not e.is_hidden_from(self.player_id)  # noqa: E731
        flags = {}
        if active:
            for name in active[0].get_attribute(AttrID.SPECIAL_CONDITIONS) or []:
                if name in _CONDITION_FLAG:
                    flags[_CONDITION_FLAG[name]] = True
        hand = area("hand")
        return {
            "active": [self._pokemon(session, p, pi) for p in active if visible(p)],
            "bench": [self._pokemon(session, p, pi) for p in bench if visible(p)],
            "benchMax": int(effective_bench_capacity(board, pid)),
            "deckCount": len(area("deck")),
            "discard": [self._card(c, pi) for c in area("discard")],
            "prize": [self._card(c, pi) if visible(c) else None for c in area("prizePile")],
            "handCount": len(hand),
            "hand": [self._card(c, pi) for c in hand] if me else None,
            **flags,
        }

    def _logs(self, session, players) -> List[Dict[str, Any]]:
        """TURN_END for each turn since the last look; MOVE_CARD for Pokemon that
        left the field for the discard pile and for own Prize cards taken
        into the hand (what the KO and Prize trackers read)."""
        logs = []
        turn = session.turn_state.turn_number
        for _ in range(max(0, turn - self._prev_turn)):
            logs.append({"type": 3, "playerIndex": 0})
        self._prev_turn = turn
        zone_now: Dict[int, Tuple[int, int, int]] = {}
        for pi, ps in enumerate(players):
            for p in ps["active"]:
                zone_now[p["serial"]] = (A_ACTIVE, pi, p["id"])
            for p in ps["bench"]:
                zone_now[p["serial"]] = (A_BENCH, pi, p["id"])
            for c in ps["discard"]:
                zone_now[c["serial"]] = (A_DISCARD, pi, c["id"])
            for c in (ps["hand"] or []):
                zone_now[c["serial"]] = (A_HAND, pi, c["id"])
            for c in ps["prize"]:
                if c is not None:
                    zone_now[c["serial"]] = (A_PRIZE, pi, c["id"])
        for serial, (area, pi, cid) in zone_now.items():
            prev = self._prev_zone.get(serial)
            if prev is None:
                continue
            if prev[0] in (A_ACTIVE, A_BENCH) and area == A_DISCARD:
                logs.append({"type": 6, "playerIndex": pi, "cardId": cid, "serial": serial,
                             "fromArea": prev[0], "toArea": A_DISCARD})
            elif prev[0] == A_PRIZE and area == A_HAND:
                logs.append({"type": 6, "playerIndex": pi, "cardId": cid, "serial": serial,
                             "fromArea": A_PRIZE, "toArea": A_HAND})
        # a face-down Prize card has no serial yet: taken Prizes show up as
        # new hand cards while the Prize pile shrank
        self._prev_zone = zone_now
        return logs

    def _observation(self, session, select: Dict[str, Any], looking=None) -> Dict[str, Any]:
        order = self._order(session)
        players = [self._player(session, pid, i) for i, pid in enumerate(order)]
        ts = session.turn_state
        if ts.turn_number != self._action_turn:
            self._action_turn, self._turn_actions = ts.turn_number, 0
        stadium_area = session.board_state.find_global_area("activeStadium")
        stadium = [self._card(s, order.index(s.owning_player_id) if s.owning_player_id in order else 0)
                   for s in (stadium_area.children if stadium_area else [])]
        first = order.index(ts.first_player_id) if ts.first_player_id in order else -1
        current = {
            "turn": ts.turn_number, "turnActionCount": self._turn_actions,
            "yourIndex": order.index(self.player_id), "firstPlayer": first,
            "supporterPlayed": bool(ts.supporter_played), "stadiumPlayed": bool(ts.stadium_played),
            "energyAttached": bool(ts.energy_attached), "retreated": bool(ts.retreated),
            "result": -1, "stadium": stadium, "looking": looking, "players": players,
        }
        return {"select": select, "logs": self._logs(session, players), "current": current}

    # ------------------------------------------------------------------
    # locating cards for options
    # ------------------------------------------------------------------

    def _where(self, session, entity) -> Optional[Dict[str, Any]]:
        """cabt option fields (area, index, playerIndex [+ energyIndex/toolIndex])."""
        board = session.board_state
        order = self._order(session)
        owner = entity.owning_player_id
        if owner not in order:
            return None
        pi = order.index(owner)
        parent = getattr(entity, "parent", None)
        if isinstance(parent, PokemonEntity) and not isinstance(entity, PokemonEntity) \
                or isinstance(parent, PokemonEntity) and not is_stacked_pokemon(entity):
            host = parent
            while isinstance(getattr(host, "parent", None), PokemonEntity):
                host = host.parent
            where = self._where(session, host)
            if where is None:
                return None
            if entity in board.attached_energies(host):
                return {**where, "energyIndex": board.attached_energies(host).index(entity), "_kind": "energy"}
            tools = [c for c in host.children
                     if c.get_attribute(AttrID.TRAINER_TYPE) == _TOOL or getattr(c, "acts_as_tool", False)]
            if entity in tools:
                return {**where, "toolIndex": tools.index(entity), "_kind": "tool"}
            return None
        zone = entity._containing_area_name()
        area = {"hand": A_HAND, "discard": A_DISCARD, "activePokemonArea": A_ACTIVE,
                "bench": A_BENCH, "prizePile": A_PRIZE, "deck": A_DECK}.get(zone)
        if area is None:
            return None
        a = board.find_player_area(owner, zone)
        children = [c for c in (a.children if a else [])
                    if zone not in ("activePokemonArea", "bench") or isinstance(c, PokemonEntity)]
        if entity not in children:
            return None
        return {"area": area, "index": children.index(entity), "playerIndex": pi}

    # ------------------------------------------------------------------
    # asking the agent
    # ------------------------------------------------------------------

    def _select(self, stype, context, options, min_count, max_count, effect=None, deck=None,
                remain_counter=0, remain_cost=0) -> Dict[str, Any]:
        return {"type": stype, "context": context, "minCount": min_count, "maxCount": max_count,
                "remainDamageCounter": remain_counter, "remainEnergyCost": remain_cost,
                "option": options, "deck": deck, "contextCard": None, "effect": effect}

    def _effect_card(self, session, source_entity_id):
        if not source_entity_id:
            return None
        e = session.board_state.get_entity(source_entity_id)
        if e is None or not hasattr(e, "archetype_id"):
            return None
        order = self._order(session)
        pi = order.index(e.owning_player_id) if e.owning_player_id in order else 0
        return self._card(e, pi)

    async def _ask(self, session, select, looking=None) -> Optional[List[int]]:
        obs = self._observation(session, select, looking)
        picks = await self.agent.act_async(obs)
        kind = f"t{select['type']}c{select['context']}"
        if self.agent.last_fallback:
            self._count(kind + ":fallback")
            return None
        n = len(select["option"])
        picks = [int(i) for i in picks if 0 <= int(i) < n]
        if not (select["minCount"] <= len(picks) <= select["maxCount"]):
            self._count(kind + ":invalid")
            return None
        if select["type"] == ST_MAIN:
            names = {O_PLAY: "play", O_ATTACH: "attach", O_EVOLVE: "evolve", O_ABILITY: "ability",
                     O_RETREAT: "retreat", O_ATTACK: "attack", O_END: "end"}
            self._count("main:" + names.get(select["option"][picks[0]]["type"], "?"))
        else:
            self._count(kind)
        return picks

    # ------------------------------------------------------------------
    # main phase
    # ------------------------------------------------------------------

    async def choose_main(self, session, player_id, target_map):
        if not await self._ensure(session, player_id):
            return await super().choose_main(session, player_id, target_map)
        try:
            return await self._choose_main(session, player_id, target_map)
        except Exception:
            logging.exception("[Z3rox] main-phase translation failed; rule bot answers")
            return await super().choose_main(session, player_id, target_map)

    async def _choose_main(self, session, player_id, target_map):
        board = session.board_state
        options, plays = [], []

        def add(option, play):
            options.append(option)
            plays.append(play)

        for entry in target_map:
            desc = (entry.get("selectableAction") or {}).get("description")
            action_id = (entry.get("selectableAction") or {}).get("actionID")
            card = board.get_entity(entry.get("entityID"))
            infos = entry.get("targetInfoLst") or []
            targets = list((infos[0].get("validTargets") if infos else None) or [])
            where = self._where(session, card) if card is not None else None
            if desc in (ACTION_PLAY_POKEMON, ACTION_PLAY_STADIUM) and where:
                add({"type": O_PLAY, "index": where["index"]}, (entry, []))
            elif desc == ACTION_USE_TRAINER and where:
                add({"type": O_PLAY, "index": where["index"]}, (entry, "trainer_targets" if targets else []))
            elif desc in (ACTION_PLAY_ENERGY, ACTION_ATTACH_TOOL, ACTION_EVOLVE) and where:
                kind = O_EVOLVE if desc == ACTION_EVOLVE else O_ATTACH
                for t in targets:
                    tw = self._where(session, board.get_entity(t)) if board.get_entity(t) else None
                    if tw and tw["area"] in (A_ACTIVE, A_BENCH):
                        add({"type": kind, "area": where["area"], "index": where["index"],
                             "inPlayArea": tw["area"], "inPlayIndex": tw["index"]}, (entry, [t]))
            elif desc == ACTION_USE_ABILITY:
                if card is not None and card.get_attribute(AttrID.TRAINER_TYPE) == TrainerType.STADIUM.value:
                    add({"type": O_ABILITY, "area": A_STADIUM, "index": 0}, (entry, []))
                elif where:
                    add({"type": O_ABILITY, "area": where["area"], "index": where["index"]}, (entry, []))
            elif desc == ACTION_RETREAT:
                add({"type": O_RETREAT}, (entry, "retreat"))
            elif desc == ACTION_USE_ATTACK:
                ability = ABILITIES_BY_ID.get(action_id)
                aid = self.pool.aid(ability) if ability is not None else 0
                add({"type": O_ATTACK, "attackId": aid}, (entry, []))
        add({"type": O_END}, None)

        select = self._select(ST_MAIN, C["MAIN"], options, 1, 1)
        picks = await self._ask(session, select)
        if picks is None:
            return await super().choose_main(session, player_id, target_map)
        self._turn_actions += 1
        if os.environ.get("Z3ROX_DEBUG"):
            self._debug_main(session, player_id, options, plays, picks[0])
        play = plays[picks[0]]
        if play is None:
            return None
        entry, targets = play
        if targets == "retreat":
            return entry, await self._retreat_targets(session, player_id, entry)
        if targets == "trainer_targets":
            return entry, await self._trainer_targets(session, player_id, entry)
        return entry, targets

    def _debug_main(self, session, player_id, options, plays, chosen):
        from spirit.game.data_utils import def_for
        board = session.board_state
        names = {O_PLAY: "PLAY", O_ATTACH: "ATTACH", O_EVOLVE: "EVOLVE", O_ABILITY: "ABILITY",
                 O_RETREAT: "RETREAT", O_ATTACK: "ATTACK", O_END: "END"}

        def label(i):
            o, play = options[i], plays[i]
            if play is None:
                return "END"
            entry = play[0]
            card = board.get_entity(entry.get("entityID"))
            nm = getattr(def_for(card.archetype_id), "display_name", "?") if card is not None else "?"
            extra = ""
            if o["type"] == O_ATTACK:
                ab = ABILITIES_BY_ID.get((entry.get("selectableAction") or {}).get("actionID"))
                extra = f" {getattr(ab, 'title', '?')}#{o.get('attackId')}"
            if o["type"] in (O_ATTACH, O_EVOLVE) and isinstance(play[1], list) and play[1]:
                t = board.get_entity(play[1][0])
                extra = " -> " + (getattr(def_for(t.archetype_id), "display_name", "?") if t else "?")
            return f"{names.get(o['type'], o['type'])} {nm}{extra}"

        act = board.active_pokemon(player_id)
        an = getattr(def_for(act.archetype_id), "display_name", "?") if act else "-"
        en = ",".join(f"{getattr(def_for(e.archetype_id), 'display_name', None) or e.archetype_id[:6]}"
                      f"{energy_provided_options(board, e)}={self._energy_units(board, e)}"
                      for e in board.attached_energies(act)) if act else ""
        logging.warning(f"[Z3rox] t{session.turn_state.turn_number} active={an}[{en}] "
                        f"chose [{label(chosen)}] of {len(options)}: "
                        + "; ".join(sorted({label(i) for i in range(len(options))})))

    async def _retreat_targets(self, session, player_id, entry) -> List[str]:
        board = session.board_state
        by_kind = {i.get("name"): i for i in (entry.get("targetInfoLst") or [])}
        bench_ids = list((by_kind.get(SelectionKind.RETREAT_NEW_ACTIVE.value) or {}).get("validTargets") or [])
        energy_ids = list((by_kind.get(SelectionKind.RETREAT_COST_ENTITY_LIST.value) or {}).get("validTargets") or [])
        bench = [board.get_entity(b) for b in bench_ids if board.get_entity(b) is not None]
        new_active = await self._pick_pokemon(session, bench, C["SWITCH"]) or (bench[0] if bench else None)
        active = board.active_pokemon(player_id)
        cost = effective_retreat_cost(board, active) if active is not None else 0
        energies = [board.get_entity(e) for e in energy_ids if board.get_entity(e) is not None]
        paid = await self._pay_energy(session, None, energies, cost, C["DISCARD_ENERGY"])
        return ([new_active.entity_id] if new_active else []) + paid

    async def _trainer_targets(self, session, player_id, entry) -> List[str]:
        board = session.board_state
        infos = entry.get("targetInfoLst") or []
        targets = [board.get_entity(t) for t in (infos[0].get("validTargets") or [])]
        targets = [t for t in targets if t is not None]
        prompt = ((infos[0].get("targetPrompt") or {}).get("id") or "") if infos else ""
        picks = await self.pick_entities(session, player_id, entry.get("entityID"), targets, 1, 0,
                                         prompt, default=[targets[0].entity_id] if targets else [])
        return picks

    # ------------------------------------------------------------------
    # picks
    # ------------------------------------------------------------------

    async def _pick_pokemon(self, session, candidates, context):
        options, ents = [], []
        for p in candidates:
            w = self._where(session, p)
            if w and w.get("_kind") is None:
                options.append({"type": O_CARD, "area": w["area"], "index": w["index"], "playerIndex": w["playerIndex"]})
                ents.append(p)
        if not options:
            return None
        picks = await self._ask(session, self._select(ST_CARD, context, options, 1, 1))
        return ents[picks[0]] if picks else None

    async def _pay_energy(self, session, source_entity_id, energies, amount, context) -> List[str]:
        board = session.board_state
        chosen: List[str] = []
        paid = 0
        remaining = list(energies)
        while paid < amount and remaining:
            options, ents = [], []
            for e in remaining:
                w = self._where(session, e)
                if not w or "energyIndex" not in w:
                    continue
                options.append({"type": O_ENERGY, "area": w["area"], "index": w["index"],
                                "playerIndex": w["playerIndex"], "energyIndex": w["energyIndex"],
                                "count": energy_provided_count(e, board)})
                ents.append(e)
            if not options:
                break
            picks = await self._ask(session, self._select(
                ST_ENERGY, context, options, 1, 1, effect=self._effect_card(session, source_entity_id),
                remain_cost=amount - paid))
            pick = ents[picks[0]] if picks else ents[0]
            chosen.append(pick.entity_id)
            paid += energy_provided_count(pick, board)
            remaining.remove(pick)
        return chosen

    async def pick_cards(self, session, player_id, source_entity_id, cards, count, minimum, prompt,
                         display_cards, default):
        return await self._pick_generic(session, player_id, source_entity_id, cards, count, minimum,
                                        prompt, display_cards, default)

    async def pick_entities(self, session, player_id, source_entity_id, cards, count, minimum, prompt,
                            default):
        return await self._pick_generic(session, player_id, source_entity_id, cards, count, minimum,
                                        prompt, None, default)

    async def _pick_generic(self, session, player_id, source_entity_id, cards, count, minimum, prompt,
                            display_cards, default):
        if not cards or not await self._ensure(session, player_id):
            return default
        try:
            board = session.board_state
            order = self._order(session)
            zone = cards[0]._containing_area_name() if hasattr(cards[0], "_containing_area_name") else ""
            opponent = getattr(cards[0], "owning_player_id", None) not in (None, player_id)
            context = _context_from_prompt(prompt, zone, opponent)
            effect = self._effect_card(session, source_entity_id)
            options, ents, deck_cards, looking = [], [], None, None
            if zone == "deck":
                deck_area = board.find_player_area(cards[0].owning_player_id, "deck")
                whole = list(display_cards) if display_cards else []
                if whole and len(whole) >= len(deck_area.children if deck_area else []):
                    seen = [c for c in deck_area.children]
                    pi = order.index(cards[0].owning_player_id)
                    deck_cards = [self._card(c, pi) for c in seen]
                    for c in cards:
                        if c in seen:
                            options.append({"type": O_CARD, "area": A_DECK, "index": seen.index(c), "playerIndex": pi})
                            ents.append(c)
                else:  # looking at some cards (top of the deck)
                    pi = order.index(cards[0].owning_player_id)
                    shown = list(display_cards) if display_cards else list(cards)
                    looking = [self._card(c, pi) for c in shown]
                    for c in cards:
                        if c in shown:
                            options.append({"type": O_CARD, "area": A_LOOKING, "index": shown.index(c), "playerIndex": pi})
                            ents.append(c)
            else:
                for c in cards:
                    w = self._where(session, c)
                    if w is None:
                        return default
                    if w.get("_kind") == "energy":
                        options.append({"type": O_ENERGY_CARD, "area": w["area"], "index": w["index"],
                                        "playerIndex": w["playerIndex"], "energyIndex": w["energyIndex"]})
                    elif w.get("_kind") == "tool":
                        options.append({"type": O_TOOL_CARD, "area": w["area"], "index": w["index"],
                                        "playerIndex": w["playerIndex"], "toolIndex": w["toolIndex"]})
                    else:
                        options.append({"type": O_CARD, "area": w["area"], "index": w["index"],
                                        "playerIndex": w["playerIndex"]})
                    ents.append(c)
            if not options:
                return default
            n_min = min(count if minimum is None else minimum, len(options))
            n_max = min(count, len(options))
            stype = ST_ATTACHED if all(o["type"] in (O_ENERGY_CARD, O_TOOL_CARD) for o in options) else ST_CARD
            picks = await self._ask(session, self._select(stype, context, options, n_min, n_max,
                                                          effect=effect, deck=deck_cards), looking)
            if picks is None:
                return default
            return [ents[i].entity_id for i in picks]
        except Exception:
            logging.exception("[Z3rox] pick translation failed; rule bot answers")
            return default

    async def choose_button(self, session, player_id, prompt, buttons, default):
        if not await self._ensure(session, player_id):
            return default
        try:
            p = (prompt or "").lower()
            if list(buttons) == [PROMPT_YES, PROMPT_NO]:
                context = C["MULLIGAN"] if "mulligan" in p else \
                    C["IS_FIRST"] if "first" in p else C["ACTIVATE"]
                picks = await self._ask(session, self._select(
                    ST_YES_NO, context, [{"type": O_YES}, {"type": O_NO}], 1, 1))
                return default if picks is None else picks[0]
            numbers = [re.fullmatch(r"\d+", str(b).strip()) for b in buttons]
            if buttons and all(numbers):
                context = C["DAMAGE_COUNTER_COUNT"] if "counter" in p else C["DRAW_COUNT"]
                options = [{"type": O_NUMBER, "number": int(b)} for b in buttons]
                picks = await self._ask(session, self._select(ST_COUNT, context, options, 1, 1))
                return default if picks is None else picks[0]
        except Exception:
            logging.exception("[Z3rox] button translation failed; rule bot answers")
        return default

    async def pick_energy_units(self, session, player_id, source_entity_id, energies, amount, prompt, default):
        if not await self._ensure(session, player_id):
            return default
        try:
            return await self._pay_energy(session, source_entity_id, list(energies), amount,
                                          C["DISCARD_ENERGY"]) or default
        except Exception:
            logging.exception("[Z3rox] energy translation failed; rule bot answers")
            return default

    async def place_counters(self, session, player_id, source_entity_id, candidates, count, minimum, default):
        if not await self._ensure(session, player_id):
            return default
        try:
            placed: Dict[str, int] = {}
            for left in range(count, 0, -1):
                p = await self._pick_pokemon_counter(session, source_entity_id, candidates, left)
                if p is None:
                    return default
                placed[p.entity_id] = placed.get(p.entity_id, 0) + 1
            return placed
        except Exception:
            logging.exception("[Z3rox] counter translation failed; rule bot answers")
            return default

    async def _pick_pokemon_counter(self, session, source_entity_id, candidates, left):
        options, ents = [], []
        for p in candidates:
            w = self._where(session, p)
            if w and w.get("_kind") is None:
                options.append({"type": O_CARD, "area": w["area"], "index": w["index"], "playerIndex": w["playerIndex"]})
                ents.append(p)
        if not options:
            return None
        picks = await self._ask(session, self._select(
            ST_CARD, C["DAMAGE_COUNTER"], options, 1, 1, effect=self._effect_card(session, source_entity_id),
            remain_counter=left))
        return ents[picks[0]] if picks else None

    async def pick_new_active(self, session, player_id, candidates, default):
        if not await self._ensure(session, player_id):
            return default
        try:
            return await self._pick_pokemon(session, candidates, C["TO_ACTIVE"]) or default
        except Exception:
            logging.exception("[Z3rox] new-active translation failed; rule bot answers")
            return default

    async def pick_setup_active(self, session, player_id, candidates, default):
        if not await self._ensure(session, player_id):
            return default
        try:
            picks = await self._pick_hand(session, candidates, C["SETUP_ACTIVE"], 1, 1)
            return picks[0] if picks else default
        except Exception:
            logging.exception("[Z3rox] setup translation failed; rule bot answers")
            return default

    async def pick_setup_bench(self, session, player_id, candidates, default):
        if not candidates or not await self._ensure(session, player_id):
            return default
        try:
            space = effective_bench_capacity(session.board_state, player_id)
            picks = await self._pick_hand(session, candidates, C["SETUP_BENCH"], 0, min(space, len(candidates)))
            return default if picks is None else picks
        except Exception:
            logging.exception("[Z3rox] setup translation failed; rule bot answers")
            return default

    async def _pick_hand(self, session, candidates, context, n_min, n_max):
        options, ents = [], []
        for c in candidates:
            w = self._where(session, c)
            if w and w["area"] == A_HAND:
                options.append({"type": O_CARD, "area": A_HAND, "index": w["index"], "playerIndex": w["playerIndex"]})
                ents.append(c)
        if not options:
            return None
        picks = await self._ask(session, self._select(ST_CARD, context, options, n_min, min(n_max, len(options))))
        return None if picks is None else [ents[i] for i in picks]
