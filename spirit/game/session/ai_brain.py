"""Decision hooks of an AIPlayer ("brain").

Every place the session used to answer for an AIPlayer on the spot (first
button, first card, first bench Pokemon ...) now asks the player's brain,
passing the answer it used to give as `default`. DefaultBrain returns that
default, so the classic bot plays exactly as before; another brain (the
Z3rox agent) overrides the decisions it can make and returns `default` for
the rest.

All hooks are async: a brain may run a model off the event loop.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple


class DefaultBrain:
    name = "default"

    async def on_game_start(self, session, player_id: str) -> None:
        return None

    async def choose_main(self, session, player_id: str,
                          target_map: List[Dict[str, Any]]) -> Optional[Tuple[Dict[str, Any], List[str]]]:
        """The main-phase play: (target_map entry, target ids), or None to end the turn."""
        from spirit.game.session.ai_policy import choose_action
        return choose_action(session, player_id, target_map)

    async def choose_button(self, session, player_id: str, prompt: str,
                            buttons: List[str], default: int) -> int:
        return default

    async def pick_cards(self, session, player_id: str, source_entity_id: Optional[str],
                         cards: List[Any], count: int, minimum: Optional[int], prompt: str,
                         display_cards: Optional[List[Any]], default: List[str]) -> List[str]:
        """Card browser (deck search, discard pile, looked-at cards ...)."""
        return default

    async def pick_entities(self, session, player_id: str, source_entity_id: Optional[str],
                            cards: List[Any], count: int, minimum: Optional[int], prompt: str,
                            default: List[str]) -> List[str]:
        """In-place pick (Pokemon in play, cards in hand)."""
        return default

    async def pick_energy_units(self, session, player_id: str, source_entity_id: Optional[str],
                                energies: List[Any], amount: int, prompt: str,
                                default: List[str]) -> List[str]:
        """Attached Energy providing at least `amount` (a retreat or discard cost)."""
        return default

    async def place_counters(self, session, player_id: str, source_entity_id: Optional[str],
                             candidates: List[Any], count: int, minimum: Optional[int],
                             default: Dict[str, int]) -> Dict[str, int]:
        """Distribute `count` damage counters: entity id -> counters."""
        return default

    async def pick_new_active(self, session, player_id: str, candidates: List[Any], default: Any) -> Any:
        """A Benched Pokemon to replace the Knocked Out Active."""
        return default

    async def pick_setup_active(self, session, player_id: str, candidates: List[Any],
                                default: Optional[Any]) -> Optional[Any]:
        return default

    async def pick_setup_bench(self, session, player_id: str, candidates: List[Any],
                               default: List[Any]) -> List[Any]:
        return default
