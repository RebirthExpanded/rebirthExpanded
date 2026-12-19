import logging
import asyncio
import copy
import random
import time
import uuid
from typing import Dict, Any, List, Optional, Sequence, Tuple, Union
from .player_abstract import GamePlayer
from .network_player import NetworkPlayer
from spirit.game.account_attributes import build_account_attributes
from .ai_player import AIPlayer
from .ai_policy import AI_ACTION_DELAY_SECONDS, choose_action
from .constants import (
    GamePhase,
    SelectionKind,
    STARTING_HAND_SIZE,
    MOVE_ANIM_DURATION_MS,
    SHUFFLE_ANIM_SECONDS,
    BENCH_CAPACITY,
    PRIZE_COUNT,
    MAX_SELECTION_RETRIES,
    MAX_TURNS,
    MAX_ACTIONS_PER_TURN,
    ACTION_COUNTDOWN_DURATION_MS,
    ACTION_TIMEOUT_MS,
    DEFAULT_SEQUENCE_DURATION_SECONDS,
    NON_REVEAL_DURATION_CUT_SECONDS,
    REVEAL_MESSAGE_NAMES,
    MAX_CLIENT_CATCHUP_SECONDS,
    CLIENT_CATCHUP_BUFFER_SECONDS,
    SEQUENCE_DURATION_SECONDS,
    FOLLOW_UP_TIMEOUT_MS,
    TURN_OFFER_LENGTH_MS,
    TARGET_TYPE_MAIN_TURN,
    EMPTY_SEQUENCE_ID,
    GAME_OPTION_TOKENS_KEY,
    GAME_OPTION_RECONNECTING_KEY,
    GAME_OPTION_RECONNECTING_VALUE,
    RECONNECT_GRACE_SECONDS,
    RECONNECT_SEQUENCE_SETTLE_SECONDS,
    FORCE_SELECTION_SETTLE_SECONDS,
    TOKEN_GX,
    TOKEN_VSTAR,
    TARGET_TYPE_ACTIVE,
    TARGET_TYPE_BENCH,
    PROMPT_SORT_COIN,
    PROMPT_SORT_GO_FIRST,
    PROMPT_SORT_MULLIGAN,
    PROMPT_HEADS,
    PROMPT_TAILS,
    PROMPT_YES,
    PROMPT_NO,
    PROMPT_CHOOSE_ACTIVE,
    PROMPT_CHOOSE_BENCH,
    PROMPT_WAIT_OPPONENT_ACTIVE,
    PROMPT_WAIT_OPPONENT_SETUP,
    PROMPT_WAIT_OPPONENT_DECISION,
    PROMPT_MULLIGAN_EXTRA_DRAW,
    PROMPT_KEEP_HAND_NO_BASIC,
    PROMPT_ANOTHER_ATTACK,
    PROMPT_TAKE_PRIZE,
    PROMPT_CHOOSE_NEW_ACTIVE,
    PROMPT_REVEAL_BASIC_FROM_PRIZE,
    PROMPT_DISCARD_BENCH,
    TEXT_COIN_TOSS_RESULT,
    TEXT_HEADS_RESULT,
    TEXT_TAILS_RESULT,
    TEXT_MULLIGAN_REVEAL_PROMPT,
    TEXT_SLEEP_CHECK,
    TEXT_WOKE_UP,
    TEXT_STILL_ASLEEP,
    TEXT_BURN_CHECK,
    TEXT_BURN_CURED,
    TEXT_STILL_BURNED,
    TEXT_CONFUSION_CHECK,
    TEXT_CONFUSION_PROCEEDS,
    TEXT_CONFUSION_HURT,
    TEXT_ATTACK_FLIP_CHECK,
    TEXT_ATTACK_FLIP_PROCEEDS,
    TEXT_ATTACK_FLIP_FAILS,
    TEXT_ATTACH_TAX_CHECK,
    TEXT_ATTACH_TAX_OK,
    TEXT_ATTACH_TAX_DISCARD,
)
from spirit.network.message_names import OutboundMsg
from spirit.game.game_sequence_packets import NestedSequence
from spirit.game.attributes import (
    AttrID,
    CardType,
    CLIENT_SPECIAL_CONDITION_NAMES,
    DeckFormat,
    GameSequence,
    PlayerAttrID,
    PokemonStage,
    SpecialConditions,
    TrainerType,
)
from spirit.game.data_utils import (
    ABILITIES_BY_ID, Ability, Activations, Triggers, def_for,
    discard_area_name, prize_value, subtypes_for, unimplemented,
)
from spirit.database.player_data import COINS_PER_WIN, COINS_PER_LOSS, grant_coins
from spirit.database.versus_data import award_match_points, get_progress
from spirit.database.async_utils import run_db


def _persist_match_result(account_id: str, coins: int, is_winner: bool,
                          award_ladder: bool = True):
    """One thread hop for a player's match-end persistence (coins + ladder points)."""
    if coins:
        grant_coins(account_id, coins)
    if award_ladder:
        award_match_points(account_id, is_winner)
from spirit.game.models.board import (
    BoardEntity, BoardState, EnergyEntity, PokemonEntity, LegendHalfEntity, LegendPokemonEntity,
    CompositePartEntity, CompositePokemonEntity, is_stacked_pokemon,
)
from spirit.game.session import legends
from spirit.game.visualizations import (
    Visualization, VisualizationArrow, VisualizationLifetime, VisualizationType,
)
from .effects import (
    EffectContext,
    resolve_activated_ability,
    resolve_attack,
    resolve_energy_attach_cost,
    resolve_energy_on_attach,
    resolve_tool_on_attach,
    resolve_trainer_effect,
    resolve_triggered_ability,
)
from .passives import (
    energy_provided_options,
    putting_into_play_blocked,
    abilities_disabled, ability_locked, active_passives, attached_card_grants, live_abilities, active_to_bench_counters,
    burn_recovery_blocked, discard_destination_for,
    effective_bench_capacity, effective_max_hp,
    effective_retreat_cost, effective_turn_draw, energy_attach_taxer, evolve_heal_amount,
    conditions_blocked, conditions_survive_evolution,
    confusion_survives_evolution,
    poison_evolution_hold,
    granted_extra_attacks, player_visualizations,
    mega_evolution_ends_turn, retreat_energy_destination,
    sleep_checkup_coin_count, tool_slots_free,
    coin_flips_forced_tails, tool_suppressed, special_energy_suppressed,
    trainer_play_blocked, retreat_flip_title,
)
from .legal_actions import (
    trainer_play_target_ids,
    ACTION_PLAY_LEGEND,
    _active_immobilized,
    PANEL_ROW_LIMIT,
    borrowed_attacks_action_id,
    borrowed_attacks_row,
    usable_borrowed_attacks,
    ACTION_ATTACH_TOOL,
    ACTION_EVOLVE,
    ACTION_PLAY_ENERGY,
    ACTION_PLAY_POKEMON,
    ACTION_PLAY_STADIUM,
    ACTION_RETREAT,
    ACTION_USE_ABILITY,
    ACTION_USE_ATTACK,
    ACTION_USE_TRAINER,
    TurnState,
    compute_legal_actions,
    copy_attack_choice_node,
    energy_provided_count,
)


# Suffixes of the client's playmat.endgame.stat.* rows on the EOG summary page.
EOG_STAT_KEYS = (
    "biggestattack", "damagedealt", "prizecardstaken", "damagehealed",
    "energyplayed", "trainersplayed", "cardsdrawn", "headsflipped",
    "tailsflipped",
)

# Recursion cap on ON_KNOCKED_OUT triggers cascading into further knockouts.
_MAX_KO_TRIGGER_DEPTH = 4

# Cap on bench-capacity enforcement passes (a discard can itself shrink capacity).
_MAX_BENCH_ENFORCE_PASSES = 4

# Ceiling on an AIPlayer prompt wait (simulated answers land in ~1.5s); a
# prompt no simulation answers must never hang the gameplay task.
AI_PROMPT_GRACE_SECONDS = 15.0


class GameOver(Exception):
    """Raised once the game has been decided; unwinds the gameplay sequence."""


class GameOptions:
    """
    Represents the gameplay options and match metadata sent to the client
    in MatchFound and SerializedGameState packets.
    
    Includes configuration for turn timers, board themes, and player-specific
    identities/cosmetics (avatars, sleeves, coins, deckboxes).
    """
    def __init__(self, turn_time: str = "45", bench_time: str = "15", theme: str = "ForestPlaymat"):
        self.turn_time: str = turn_time
        self.bench_time: str = bench_time
        self.theme: str = theme
        
        # Player-specific cosmetics and profiles: { player_id: dict }
        self._player_options: Dict[str, Dict[str, str]] = {}

    def add_player(
        self,
        player_id: str,
        name: str,
        avatar_items: List[str],
        sleeve_id: str,
        coin_id: str,
        deckbox_id: str
    ):
        """Registers a player's screen name and selected deck cosmetics for the match."""
        self._player_options[player_id] = {
            f"avatarProfile_name_{player_id}": name,
            f"avatarProfile_{player_id}": ",".join(avatar_items),
            f"gameExtrasSleeve_{player_id}": sleeve_id,
            f"gameExtrasCoin_{player_id}": coin_id,
            # Empty deckbox extras force the client's dependency-free TwoTone box
            # (see the DeckBoxType note above). Leaving these as the GUID/image name
            # routes through the broken cosmetic-bundle texture path -> white box.
            f"gameExtrasDeckBox_{player_id}": "",
            f"gameExtrasDeckImage_{player_id}": "",
        }

    def to_dict(self) -> Dict[str, str]:
        """Serializes the game options into the dictionary structure expected by the client."""
        serialized = {
            "turnTime": self.turn_time,
            "benchTime": self.bench_time,
            "theme": self.theme,
        }
        for player_id, options in self._player_options.items():
            serialized.update(options)
        return serialized


class GameSession:
    # Pacing sleeps for client choreography; headless harnesses flip this off.
    choreography_pauses: bool = True

    def __init__(self, game_id: str, pairing: Dict[str, Any]):
        self.game_id: str = game_id
        self.pairing: Dict[str, Any] = pairing
        self.is_solo: bool = pairing.get("is_solo", False)
        
        self.players: Dict[str, GamePlayer] = {}
        self._initialize_players()
        self.ready_players: set = set()
        # Live clients waiting for their reconnect playmat scene to send PlayerReady.
        self._reconnecting: set = set()
        # Network players with no currently bound socket.
        self._disconnected: set = set()
        self._connection_resumed = asyncio.Event()
        self._connection_resumed.set()
        self._connection_pause_event = asyncio.Event()
        # Reconnect snapshots target only clients that actually left.
        self._resync_epoch: int = 0
        self._resync_players: set = set()
        self._resync_ready: set = set()
        self._resync_inflight: Dict[str, object] = {}
        self._offers_to_restore: set = set()
        self._restoring_offers: set = set()
        self._pause_prompts: Dict[str, str] = {}
        # Keeps Start/inner/Stop runs contiguous with reconnect control packets.
        self._wire_lock = asyncio.Lock()
        self._last_sequence_sent_at: float = 0.0
        # Per human player: monotonic timestamp when THAT client's sequence
        # pump should have finished playing the brackets sent to it. Each
        # client plays its own stream, so a bracket sent to both viewers
        # separately (hidden information) costs each of them one playback,
        # not the sum of the two.
        self._client_caught_up_at: Dict[str, float] = {}
        # The same clock charged at the full table durations (no
        # NON_REVEAL_DURATION_CUT_SECONDS): the offer may go out on the cut
        # clock, but the player's idle timer starts on this one, when the
        # client should really have finished playing the brackets before it.
        self._client_full_caught_up_at: Dict[str, float] = {}
        # Cleared while an authoritative state transition is being applied.
        self._state_checkpoint = asyncio.Event()
        self._state_checkpoint.set()
        self._state_unit_tasks: Dict[asyncio.Task, int] = {}
        self._prompt_checkpoint_tasks: set = set()
        # detached account_id -> grace-window timer task (awards the win on expiry).
        self._grace_tasks: Dict[str, asyncio.Task] = {}

        self._state_dispatched: bool = False
        self.gameplay_task: Optional[asyncio.Task] = None
        # Fire-and-forget tasks (AI simulations) kept referenced until done
        self._background_tasks: set = set()

        self.game_phase: str = GamePhase.INIT
        self.coin_flip_caller_id: Optional[str] = None
        self.coin_flip_winner_id: Optional[str] = None
        # The player who takes the first turn, decided by the go-first choice.
        self.first_player_id: Optional[str] = None
        # Turn-loop bookkeeping (turn number, once-per-turn flags, entry turns).
        self.turn_state = TurnState()
        # entity_id -> stat-modifier PiPs (attr 200370) applied this turn, so
        # they clear when the turn ends (Power Tablet's damage boost).
        # Managed PiPs (attr 200370): handle -> Visualization, each with a
        # lifetime the turn boundaries expire.
        self._visualizations: Dict[str, Visualization] = {}
        # entity_id -> coins flipped at Pokemon Checkup while Asleep (waking
        # needs ALL heads; Snorlax's Thumping Snore sets 2).
        self.sleep_checkup_coins: Dict[str, int] = {}
        # entity_id -> damage-counter multiplier while Poisoned (10 * count
        # dealt each checkup; default 1).
        self.poison_counters: Dict[str, int] = {}
        # entity_id -> damage counters a Confused tails puts on it (3 unless
        # an effect said otherwise -- Lanturn's Disorienting Flash).
        self.confusion_counters: Dict[str, int] = {}
        # entity_id -> turn number Paralyzed was applied (cures after the
        # checkup following the OWNER's next turn, not the same turn).
        self.paralyzed_since: Dict[str, int] = {}
        # Reentrancy guard for enforce_bench_capacity (a discard toggles passives).
        self._enforcing_bench: bool = False
        # Cross-turn scheduled effects (ctx.schedule_at_checkup): entries of
        # {fire_at_checkup_of_turn, guard, effect}, run at checkup start.
        self.scheduled_effects: List[Dict[str, Any]] = []
        # "Take another turn after this one. (Skip Pokemon Checkup.)" --
        # granted mid-turn to the active player (Star Chronos, Yoga Loop).
        self.extra_turn_pending: bool = False
        # entity_id -> last effective max HP broadcast for it; lets
        # resync_effective_max_hp keep damage constant when a suppression
        # passive (Tool Jammer) flips a bonus on/off without a stack change.
        self._effective_max_seen: Dict[str, int] = {}
        # Energy entities whose ENERGY_INFO was rewritten to live options.
        self._energy_info_synced: set = set()
        # Pokemon cards attached "as a Special Energy card" whose client
        # entity is (or was) an Energy: reintroduce_former_energy.
        self.acting_energy_ids: set = set()
        # Per-player EOG summary counters (playmat.endgame.stat.* suffixes).
        self.game_stats: Dict[str, Dict[str, int]] = {
            pid: {} for pid in pairing["players"].keys()
        }
        # Per-player damage credited per card for the EOG MVP pick:
        # {player_id: {archetype_guid: [total_damage, name_loc_key]}}
        self.mvp_damage: Dict[str, Dict[str, list]] = {
            pid: {} for pid in pairing["players"].keys()
        }
        self.match_started_at: float = time.time()
        # Set by declare_winner: {"winner", "loser", "reason"} once decided.
        self.game_result: Optional[Dict[str, str]] = None
        # Per-player selection offer counters. The pregame coin flip uses
        # counters 1-2, so later offers continue from 3.
        self._selection_counters: Dict[str, int] = {
            pid: 2 for pid in pairing["players"].keys()
        }

        # Initialize the virtual OOP Board State and populate player decks
        self.board_state = BoardState(self.game_id, list(self.players.keys()))
        self.board_state.turn_state = self.turn_state
        # Passives that ask "does it have damage counters" from inside a
        # lock scan (Shadow Box) read the last settled max HP here rather
        # than starting another passive scan.
        self.board_state.effective_max_seen = self._effective_max_seen
        self.board_state.format_guid = self._match_format_guid()
        for player_id, player in self.players.items():
            self.board_state.populate_deck(player_id, player.active_deck)
            # Dynamically update the PlayerEntity NAME attribute to the player's screen name
            player_entity = self.board_state.find_player_entity(player_id)
            if player_entity:
                player_entity.set_attribute(AttrID.NAME, player.screen_name)

    def _spawn(self, coro) -> asyncio.Task:
        """Creates a tracked background task that self-removes when done."""
        task = asyncio.create_task(coro)
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)
        return task

    async def choreo_pause(self, seconds: float):
        """Sleep that paces client animations; no-op when pauses are disabled."""
        if self.choreography_pauses:
            await asyncio.sleep(seconds)

    @staticmethod
    def _bracket_reveals_cards(inner_messages) -> bool:
        """True when a bracket (nested children included) presents a hidden
        card to its viewer."""
        for msg in inner_messages:
            if isinstance(msg, NestedSequence):
                if GameSession._bracket_reveals_cards(msg.messages):
                    return True
            elif isinstance(msg, dict) and msg.get("name") in REVEAL_MESSAGE_NAMES:
                return True
        return False

    def _note_client_animation(self, sequence_name: str, player_id: Optional[str],
                               reveals_cards: bool = False):
        """Extends the estimated time until `player_id`'s sequence pump is idle.
        Brackets that do not reveal a card are charged
        NON_REVEAL_DURATION_CUT_SECONDS less."""
        if player_id is None:
            return
        name = getattr(sequence_name, "value", sequence_name) or ""
        duration = SEQUENCE_DURATION_SECONDS.get(
            name, DEFAULT_SEQUENCE_DURATION_SECONDS
        )
        now = time.monotonic()
        full = self._client_full_caught_up_at.get(player_id, 0.0)
        self._client_full_caught_up_at[player_id] = max(full, now) + duration
        if not reveals_cards:
            duration = max(0.0, duration - NON_REVEAL_DURATION_CUT_SECONDS)
        current = self._client_caught_up_at.get(player_id, 0.0)
        self._client_caught_up_at[player_id] = max(current, now) + duration

    def _client_catchup_remaining(self, player_id: Optional[str] = None,
                                  full: bool = False) -> float:
        """Seconds until queued playmat animations are estimated to finish --
        on `player_id`'s client, or on the slowest human client when None.
        full=True reads the uncut clock (idle-timer start)."""
        if not self.choreography_pauses:
            return 0.0
        clock = self._client_full_caught_up_at if full else self._client_caught_up_at
        if player_id is not None:
            caught_up = clock.get(player_id, 0.0)
        else:
            caught_up = max(clock.values(), default=0.0)
        remaining = caught_up - time.monotonic()
        return min(MAX_CLIENT_CATCHUP_SECONDS, max(0.0, remaining))

    async def _wait_for_client_catchup(self, extra_seconds: float = 0.0,
                                       player_id: Optional[str] = None):
        """Blocks until estimated client playback has caught up with the wire
        (on `player_id`'s client, or every human client when None)."""
        remaining = self._client_catchup_remaining(player_id)
        if remaining > 0:
            remaining += max(0.0, extra_seconds)
        if remaining <= 0:
            return
        if remaining >= 0.3:
            logging.info(
                f"[Session {self.game_id}] Waiting {remaining:.1f}s for "
                "client animations to catch up."
            )
        await self.choreo_pause(remaining)

    async def _run_state_unit(self, awaitable):
        """Runs one authoritative state transition as a reconnect checkpoint."""
        task = asyncio.current_task()
        self._state_unit_tasks[task] = self._state_unit_tasks.get(task, 0) + 1
        self._refresh_state_checkpoint()
        try:
            return await awaitable
        finally:
            depth = self._state_unit_tasks.get(task, 1) - 1
            if depth:
                self._state_unit_tasks[task] = depth
            else:
                self._state_unit_tasks.pop(task, None)
                self._prompt_checkpoint_tasks.discard(task)
            self._refresh_state_checkpoint()

    def _refresh_state_checkpoint(self):
        active = set(self._state_unit_tasks)
        if not active or active.issubset(self._prompt_checkpoint_tasks):
            self._state_checkpoint.set()
        else:
            self._state_checkpoint.clear()

    def _mark_prompt_checkpoint(self):
        """Marks an input wait as a stable point for reconnect snapshots."""
        self._prompt_checkpoint_tasks.add(asyncio.current_task())
        self._refresh_state_checkpoint()

    def _leave_prompt_checkpoint(self):
        self._prompt_checkpoint_tasks.discard(asyncio.current_task())
        self._refresh_state_checkpoint()

    def cleanup(self):
        """Cancels any pending futures, tasks, and cleans up references."""
        logging.info(f"[Session {self.game_id}] Cleaning up session.")
        # 1. Cancel player pending choices
        for player in self.players.values():
            fut = getattr(player, "pending_choice_future", None)
            if fut is not None:
                if not fut.done():
                    fut.cancel()

        # 2. Cancel background AI-simulation tasks
        for task in list(self._background_tasks):
            if not task.done():
                task.cancel()
        self._background_tasks.clear()

        # 3. Cancel gameplay task if any (unless we're running inside it)
        try:
            current = asyncio.current_task()
        except RuntimeError:
            current = None
        task = self.gameplay_task
        if task is not None and not task.done() and task is not current:
            task.cancel()
            logging.info(f"[Session {self.game_id}] Cancelled active gameplay sequence task.")

    def _initialize_players(self):
        """Wraps physical connections or AI players under the uniform GamePlayer abstraction."""
        for account_id, info in self.pairing["players"].items():
            client = info["client"]
            deck = info["deck"]
            
            if client is None:
                # Mock AI Bot, played by the brain of its bot deck.
                logging.info(f"[Session {self.game_id}] Initializing AI Bot as opponent.")
                brain = None
                if info.get("bot_deck"):
                    try:
                        from spirit.game import bot_decks
                        brain = bot_decks.get(info["bot_deck"]).make_brain()
                    except Exception:
                        logging.exception(f"[Session {self.game_id}] bot brain unavailable; rule bot plays")
                self.players[account_id] = AIPlayer(
                    bot_id=account_id,
                    bot_name="Bot",
                    deck_data=deck,
                    session=self,
                    brain=brain,
                )
            else:
                # Real TCP player
                logging.info(f"[Session {self.game_id}] Initializing NetworkPlayer for {client.player.username}.")
                self.players[account_id] = NetworkPlayer(
                    client_handler=client,
                    deck_data=deck
                )

    def _player_rating(self, player) -> int:
        """Ladder rating for the upset-NUX comparison: 1000 + all-time versus points.

        Reads a prefetched cache (populated off the event loop in start()) to avoid a
        blocking SQLite read on the loop; falls back to a direct read for headless
        tests that build gameOptions without the prefetch."""
        account_id = getattr(player, "account_id", None)
        if not isinstance(player, NetworkPlayer) or not account_id:
            return 1000
        cache = getattr(self, "_rating_cache", None)
        if cache is not None and account_id in cache:
            return cache[account_id]
        _, all_time = get_progress(account_id, "")
        return 1000 + all_time

    def _prefetch_ratings(self) -> Dict[str, int]:
        """Reads every NetworkPlayer's rating in one thread hop (called via run_db)."""
        ratings = {}
        for account_id, player in self.players.items():
            if isinstance(player, NetworkPlayer):
                _, all_time = get_progress(account_id, "")
                ratings[account_id] = 1000 + all_time
        return ratings

    def _build_game_options(self) -> Dict[str, Any]:
        """Builds the full gameOptions dict (cosmetics, tokens, elo, tournament ID)."""
        options = GameOptions(turn_time="45", bench_time="15", theme="ForestPlaymat")

        for player_id, player in self.players.items():
            # Add player metadata and cosmetics to options
            options.add_player(
                player_id=player_id,
                name=player.screen_name,
                avatar_items=player.avatar_items,
                sleeve_id=player.sleeve_id,
                coin_id=player.coin_id,
                deckbox_id=player.deckbox_id
            )

        game_options_dict = options.to_dict()

        # A marker is on the playmat because the format allows the mechanic,
        # or failing that because someone's deck earns it. Whether it has been
        # spent is the PlayerEntity attribute, which the client reads
        # separately when it builds the token (PieGXToken.setupAnimator).
        tokens = []
        if self._format_owns_both_markers():
            tokens = [TOKEN_GX, TOKEN_VSTAR]
        else:
            for player_id in self.players:
                kinds = self.board_state.token_kinds.get(player_id) or {}
                if kinds.get("GX") and TOKEN_GX not in tokens:
                    tokens.append(TOKEN_GX)
                if kinds.get("VSTAR") and TOKEN_VSTAR not in tokens:
                    tokens.append(TOKEN_VSTAR)
        if tokens:
            game_options_dict[GAME_OPTION_TOKENS_KEY] = ",".join(tokens)

        # showPlayerUpsetNUX (G.D) float.Parses gameOptions["eloRating_<id>"]
        # unguarded for every match participant — the key must exist.
        for player_id, player in self.players.items():
            game_options_dict[f"eloRating_{player_id}"] = str(
                self._player_rating(player)
            )

        # Legacy bracket matches: the client's TournamentManager reads this key
        legacy_ctx = self.pairing.get("legacy_tournament")
        if legacy_ctx:
            game_options_dict["TournamentID"] = str(legacy_ctx["tournament_id"])

        return game_options_dict

    # Formats where both markers belong on the mat whatever the decks hold.
    _BOTH_MARKER_FORMATS = frozenset(
        {DeckFormat.EXPANDED.value, DeckFormat.UNLIMITED.value})

    def _match_format_guid(self) -> str:
        """The match's format GUID, from the queue name -- which is what the
        session knows. A queue that names no format (Friend, SinglePlayer,
        Tournament_<id>) is Expanded here, this server's format."""
        from spirit.game.format_manager import FormatManager
        guid = FormatManager().resolve_format_guid(
            (getattr(self, "pairing", None) or {}).get("queue_name") or "")
        return guid or DeckFormat.EXPANDED.value

    def _format_owns_both_markers(self) -> bool:
        """Whether this match puts both markers out regardless of deck contents.

        The marker is a game accessory, not a card: in Expanded you have your
        GX and VSTAR markers on the mat and may simply never use them. The
        deck scan that used to decide this reads the DECK, so a deck whose
        only VSTAR Power is Forest Seal Stone's Star Alchemy -- a Tool, not a
        VSTAR Pokemon -- got no marker at all.

        The format comes from the queue name, which is what the session knows.
        A queue that names no format (Friend, SinglePlayer, Tournament_<id>)
        is Expanded here, this server's format; Standard and Legacy keep the
        deck scan, where a marker with nothing to spend it on is clutter.
        """
        return self._match_format_guid() in self._BOTH_MARKER_FORMATS

    def _mark_token_spent(self, player_id: str, attr) -> None:
        """Raise the playmat marker's spent flag.

        PieGXToken.setupAnimator reads it when it builds the token, so this is
        what restores the used face after a reconnect or a scene rebuild. The
        in-game flip rides the attack's own sequence.
        """
        player_entity = self.board_state.find_player_entity(player_id)
        if player_entity is not None:
            player_entity.set_attribute(attr, True)

    def _build_match_found_payload(self, reconnecting: bool = False) -> Dict[str, Any]:
        """Builds the MatchFound payload; shared by initial start and reconnect.

        Reads the full gameOptions persisted on board_state (set by start()); the
        Reconnecting flag makes the client rebuild the match model from gameOptions
        and jump straight to the playmat scene.
        """
        # board_state.game_options starts as a bare {"theme": ...}; start() replaces
        # it with the full cosmetics/elo dict before this is ever called. Rebuild
        # defensively only if that hasn't happened yet (no per-player elo keys).
        game_options_dict = self.board_state.game_options
        if not any(k.startswith("eloRating_") for k in game_options_dict):
            game_options_dict = self._build_game_options()
            self.board_state.game_options = game_options_dict
        # Solo/bot matches have no social-roster entry for the AI, so F.w.configureOpponent
        # KeyNotFound-crashes unless we take the reconnect path that rebuilds the
        # match model from gameOptions (same flag used after a disconnect).
        if reconnecting or self.is_solo:
            # Flag on a copy so it never leaks into the persistent SGS gameOptions.
            game_options_dict = {
                **game_options_dict,
                GAME_OPTION_RECONNECTING_KEY: GAME_OPTION_RECONNECTING_VALUE,
            }
        return {
            "gameID": self.game_id,
            "players": list(self.players.keys()),
            "gameOptions": game_options_dict,
        }

    async def start(self):
        """Fires the MatchFound packet to notify clients of the finalized match and start transition."""
        logging.info(f"[Session {self.game_id}] Starting GameSession.")

        # Prefetch ladder ratings off the event loop so _build_game_options never
        # blocks the loop on SQLite reads.
        self._rating_cache = await run_db(self._prefetch_ratings)

        # Build the full gameOptions (cosmetics/tokens/elo) once and persist it so
        # both MatchFound and SerializedGameState carry player avatars/cosmetics.
        self.board_state.game_options = self._build_game_options()

        # Broadcast MatchFound packet to all active players
        await self.broadcast_packet(
            OutboundMsg.MATCH_FOUND.value, self._build_match_found_payload()
        )

    def _unique_recipients(self, players=None):
        """Yields (player_id, player) once per distinct client handler (AI players always yielded)."""
        pid_by_obj = {id(p): pid for pid, p in self.players.items()}
        candidates = self.players.values() if players is None else players
        seen_clients = set()
        for player in candidates:
            if isinstance(player, NetworkPlayer) and player.client_handler:
                key = id(player.client_handler)
                if key in seen_clients:
                    continue
                seen_clients.add(key)
            yield pid_by_obj.get(id(player)), player

    async def broadcast_packet(self, name: str, value: Dict[str, Any], flags: int = 0):
        """Utility to send a packet to all network-connected players in the match, ensuring no duplicate transmission to any single client handler."""
        async def send_all():
            tasks = [player.send_packet(name, value, flags)
                     for _, player in self._unique_recipients()]
            if tasks:
                await asyncio.gather(*tasks)

        if name == OutboundMsg.SEQUENCE_MESSAGE.value:
            if getattr(self, "_game_ending", False) or self.game_phase == GamePhase.GAME_OVER:
                raise GameOver()
            async with self._wire_lock:
                await send_all()
        else:
            await send_all()

    @staticmethod
    def _build_msg(name: str, value: Dict[str, Any]) -> Dict[str, Any]:
        """Builds the polymorphic {name, value} envelope for a nested game message."""
        return {"name": name, "value": value}

    def _sequence_envelope(self, sequence_id: str, msg: Dict[str, Any]) -> Dict[str, Any]:
        """Wraps a nested game message inside a SequenceMessage payload."""
        return {
            "sequenceID": sequence_id,
            "gameID": self.game_id,
            "msg": msg,
        }

    async def send_game_sequence(
        self,
        players: List[GamePlayer],
        name: str,
        inner_messages: Sequence[Union[Dict[str, Any], NestedSequence]],
    ):
        """Sends a COMPLETE Start/Stop sequence bracket to the given players.

        The client's SequenceParser only hands a sequence to the visual pump once
        its StopSequence arrives, so a bracket must never be left open while the
        server waits on player input -- nothing renders until it is closed.
        Sequence commands like OpponentPickingHeadsOrTails (M.Q) additionally
        no-op when the bracket contains zero inner messages. ActivePlayerSet
        accepts an empty bracket to dismiss the pregame coin screen silently.
        """
        if getattr(self, "_game_ending", False) or self.game_phase == GamePhase.GAME_OVER:
            # The game is over (end_game started): unwind the caller instead
            # of drawing on a board the client has already left.
            raise GameOver()
        # Accept GameSequence enum members or raw strings.
        name = getattr(name, "value", name)
        sequence_id = str(uuid.uuid4())
        packets = [
            self._sequence_envelope(sequence_id, self._build_msg(
                OutboundMsg.START_SEQUENCE.value,
                {"gameID": self.game_id, "sequenceID": sequence_id, "name": name},
            )),
        ]
        for msg in inner_messages:
            if isinstance(msg, NestedSequence):
                packets.extend(self._nested_sequence_envelopes(msg))
            else:
                packets.append(self._sequence_envelope(sequence_id, msg))
        packets.append(
            self._sequence_envelope(sequence_id, self._build_msg(
                OutboundMsg.STOP_SEQUENCE.value,
                {"gameID": self.game_id, "sequenceID": sequence_id, "name": name},
            ))
        )
        reveals_cards = self._bracket_reveals_cards(inner_messages)
        async with self._wire_lock:
            for player_id, player in self._unique_recipients(players):
                for packet in packets:
                    await player.send_packet(OutboundMsg.SEQUENCE_MESSAGE.value, packet)
                if isinstance(player, NetworkPlayer):
                    self._note_client_animation(name, player_id, reveals_cards)
            self._last_sequence_sent_at = time.monotonic()

    def _nested_sequence_envelopes(self, nested: NestedSequence) -> List[Dict[str, Any]]:
        """Builds the Start/inner/Stop envelope run for a child sequence.

        Every envelope rides the CHILD's sequenceID: the parser stacks the
        child on StartSequence and requires inner messages to match the
        innermost open sequence.
        """
        child_id = str(uuid.uuid4())
        return [
            self._sequence_envelope(child_id, self._build_msg(
                OutboundMsg.START_SEQUENCE.value,
                {"gameID": self.game_id, "sequenceID": child_id, "name": nested.name},
            )),
            *(self._sequence_envelope(child_id, msg) for msg in nested.messages),
            self._sequence_envelope(child_id, self._build_msg(
                OutboundMsg.STOP_SEQUENCE.value,
                {"gameID": self.game_id, "sequenceID": child_id, "name": nested.name},
            )),
        ]

    async def prompt_selection_message(
        self,
        player: GamePlayer,
        msg_name: str,
        value: Dict[str, Any],
        expected_counter: Optional[int] = None,
        idle_timeout_ms: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Sends a SelectionMessage prompt and waits inline for the reply.

        The prompt rides a standalone SequenceMessage with the empty GUID so it
        executes exactly once (queued pump only). A bare top-level selection
        message is processed twice by the client -- synchronously in
        SessionProvider.Update and again by the Sequences pump -- causing a
        double Selection.BeginOffer.

        expected_counter guards against STALE replies: the client's drag-drop
        path can emit a duplicate response for an already-answered offer
        (l.F.dragEnded advances the root twice), which must not be allowed to
        resolve the NEXT offer. Replies echoing a different counter are
        discarded and the wait continues.
        """
        if self.game_phase == GamePhase.GAME_OVER:
            raise GameOver()
        await self._wait_for_connection_resume()
        # Every offer to a human runs a timer (Spirit-PTCGO 1f8ab0c1): the
        # main turn offer the action timeout, a follow-up selection (a pick,
        # a dialog) FOLLOW_UP_TIMEOUT_MS -- an untimed follow-up left the
        # inactivity timer stalled for good.
        main_offer = msg_name == OutboundMsg.SELECTION_WITH_TARGETS_AND_ACTIONS_REQUIRED.value
        if idle_timeout_ms is None:
            idle_timeout_ms = ACTION_TIMEOUT_MS if main_offer else FOLLOW_UP_TIMEOUT_MS
        timed = isinstance(player, NetworkPlayer)
        if timed:
            # SetIdleTimer is processed immediately, while the offer waits on
            # the sequence pump. Hold both until animations should have landed
            # so the 15s inactivity window is not consumed by playback.
            # Only the offered player's own playback matters for their timer.
            offered_id = next((pid for pid, p in self.players.items() if p is player), None)
            await self._wait_for_client_catchup(CLIENT_CATCHUP_BUFFER_SECONDS, offered_id)
            await self._wait_for_connection_resume()
            if self.game_phase == GamePhase.GAME_OVER:
                raise GameOver()
            # The offer can go now; the client shows it only after playing
            # what is queued before it, which the uncut clock estimates.
            timer_delay = self._client_catchup_remaining(offered_id, full=True)
            if isinstance(value, dict):
                # Zero-length custom choices hide the prompt bar, not the
                # server deadline (Spirit-PTCGO 8ec0c9d7).
                hide_choice_timer = (
                    msg_name == OutboundMsg.CUSTOM_CHOICE_REQUIRED.value
                    and value.get("offerLength") == 0
                )
                value = dict(value,
                             offerLength=0 if hide_choice_timer else idle_timeout_ms,
                             startingTimestamp=int((time.time() + timer_delay) * 1000))
        envelope = self._sequence_envelope(
            EMPTY_SEQUENCE_ID, self._build_msg(msg_name, value)
        )
        loop = asyncio.get_running_loop()
        player.pending_choice_future = loop.create_future()
        player._pending_offer = (OutboundMsg.SEQUENCE_MESSAGE.value, envelope, 0)
        remaining = max(0.0, (idle_timeout_ms or 0) / 1000)
        timer_running = False
        async with self._wire_lock:
            await player.send_packet(OutboundMsg.SEQUENCE_MESSAGE.value, envelope)
        if timed:
            # Start the stock timer when the offer should be on screen, not
            # while the client is still animating the opponent's turn. A reply
            # before then (estimates run long) skips the start entirely.
            if timer_delay > 0:
                await asyncio.wait({player.pending_choice_future}, timeout=timer_delay)
            if not player.pending_choice_future.done():
                await self._send_idle_timer(player, idle_timeout_ms or 0)
                timer_running = remaining > 0
        try:
            while True:
                self._mark_prompt_checkpoint()
                wait_status = "reply"
                try:
                    if isinstance(player, AIPlayer):
                        # AI prompts resolve only via simulated tasks (pregame coin
                        # flip); anything else must never hang the gameplay task.
                        try:
                            reply = await asyncio.wait_for(
                                player.pending_choice_future, AI_PROMPT_GRACE_SECONDS
                            )
                        except asyncio.TimeoutError:
                            logging.error(
                                f"[Session {self.game_id}] Prompt '{msg_name}' hit "
                                f"the wire for AI player {player.screen_name} with "
                                f"no auto-answer; returning a null selection."
                            )
                            return {"selection": None}
                    elif timed:
                        if remaining <= 0:
                            wait_status = "timeout"
                            reply = None
                        else:
                            pause_wait = asyncio.create_task(
                                self._connection_pause_event.wait()
                            )
                            wait_started = loop.time()
                            try:
                                done, _ = await asyncio.wait(
                                    {player.pending_choice_future, pause_wait},
                                    timeout=remaining,
                                    return_when=asyncio.FIRST_COMPLETED,
                                )
                            finally:
                                remaining = max(
                                    0.0, remaining - (loop.time() - wait_started)
                                )
                                if not pause_wait.done():
                                    pause_wait.cancel()
                                await asyncio.gather(
                                    pause_wait, return_exceptions=True
                                )
                            if player.pending_choice_future in done:
                                reply = player.pending_choice_future.result()
                            elif pause_wait in done:
                                wait_status = "pause"
                                reply = None
                            else:
                                wait_status = "timeout"
                                reply = None
                    else:
                        reply = await player.pending_choice_future
                finally:
                    self._leave_prompt_checkpoint()

                if self.game_phase == GamePhase.GAME_OVER:
                    raise GameOver()
                if wait_status == "timeout" and not self._connection_resumed.is_set():
                    wait_status = "pause"
                if wait_status == "pause":
                    if (player.account_id in self._disconnected
                            or player.account_id in self._reconnecting):
                        self._offers_to_restore.add(player.account_id)
                    if timer_running:
                        await self._send_idle_timer(player, 0)
                        timer_running = False
                    await self._wait_for_connection_resume()
                    if remaining > 0:
                        await self._send_idle_timer(
                            player, round(remaining * 1000)
                        )
                        timer_running = True
                    continue
                if wait_status == "timeout":
                    async with self._wire_lock:
                        await player.send_packet(
                            OutboundMsg.SET_IDLE_TIMER.value,
                            self._idle_timer_payload(player.account_id, 0),
                        )
                        await player.send_packet(
                            OutboundMsg.FORCE_SELECTION_FINISHED.value, {}
                        )
                    timer_running = False
                    await self.choreo_pause(FORCE_SELECTION_SETTLE_SECONDS)
                    logging.info(
                        f"[Session {self.game_id}] {player.screen_name}'s "
                        f"selection timer expired ({msg_name})."
                    )
                    # A timed-out follow-up returns a null selection: the
                    # pick's own retry/fallback resolves it (an optional pick
                    # is declined, a forced one re-offers and then defaults),
                    # so the game moves on instead of being forfeited.
                    return {
                        "selection": None,
                        "counter": expected_counter,
                        "_timed_out": True,
                    }

                reply_counter = reply.get("counter") if isinstance(reply, dict) else None
                if expected_counter is None or reply_counter in (None, expected_counter):
                    if timer_running:
                        await self._send_idle_timer(player, 0)
                        timer_running = False
                    await self._wait_for_connection_resume()
                    return reply
                logging.info(
                    f"[Session {self.game_id}] Ignoring stale selection reply "
                    f"(counter {reply_counter}, expected {expected_counter}): {reply}"
                )
                player.pending_choice_future = loop.create_future()
        finally:
            self._leave_prompt_checkpoint()
            if timer_running:
                await self._send_idle_timer(player, 0)
            player.pending_choice_future = None
            player._pending_offer = None

    @staticmethod
    def _idle_timer_payload(player_id: str, remaining_ms: int) -> Dict[str, Any]:
        """Builds the stock playmat timer payload for a remaining duration."""
        remaining_ms = max(0, int(remaining_ms))
        countdown_ms = min(ACTION_COUNTDOWN_DURATION_MS, remaining_ms)
        return {
            "playerID": player_id,
            "inactivityDuration": remaining_ms - countdown_ms,
            "endTurnDuration": countdown_ms,
            "forced": False,
        }

    async def _send_idle_timer(self, player: NetworkPlayer, remaining_ms: int):
        """Starts, restarts, or stops one player's stock playmat timer."""
        async with self._wire_lock:
            await player.send_packet(
                OutboundMsg.SET_IDLE_TIMER.value,
                self._idle_timer_payload(player.account_id, remaining_ms),
            )

    async def _send_pause_prompt(
        self, player: GamePlayer, prompt_text: str, remember: bool = True
    ):
        """Shows the center-screen prompt override on one client.

        PauseOnPromptEffect (m.l) with doPause=false displays `prompt` in the
        middle of the playmat and hides the Next button for as long as it is
        up (NextButton checks OverrideShowPrompt). It stays until
        ClosePauseOnPromptEffect.
        """
        if remember:
            self._pause_prompts[player.account_id] = prompt_text
        async with self._wire_lock:
            await player.send_packet(
                OutboundMsg.SEQUENCE_MESSAGE.value,
                self._pause_prompt_envelope(prompt_text),
            )

    async def _send_close_pause_prompt(self, player: GamePlayer):
        """Clears the center-screen prompt override (harmless if none is up)."""
        self._pause_prompts.pop(player.account_id, None)
        async with self._wire_lock:
            await player.send_packet(
                OutboundMsg.SEQUENCE_MESSAGE.value,
                self._close_pause_prompt_envelope(),
            )

    def _choice_offer_value(self, selecting_player_id: str, buttons: List[str]) -> Dict[str, Any]:
        """Builds a CustomChoiceOfferMessage value describing the opponent's pending choice.

        With a null sourceEntity the client-side command (D.x) is a pure no-op,
        but its presence inside an OpponentPickingHeadsOrTails /
        OpponentChoosingToGoFirst bracket satisfies the >=1-command requirement
        and -- because it is NOT the observer command (b.O) -- steers the coin
        dialog into the two-player "OpponentPicks..." animator states instead of
        the spectator-only "ObservePlayerXPicks..." chain.
        """
        return {
            "gameID": self.game_id,
            "selectingPlayer": selecting_player_id,
            "prompt": {"id": ""},
            "buttons": [{"id": button} for button in buttons],
            "offerLength": 30000,
            "sourceEntity": None,
            "selection": None,
            "correctChoice": None,
        }

    async def receive_player_action(
        self,
        account_id: str,
        action_data: Dict[str, Any],
        client_handler=None,
    ):
        """Handler for receiving target or action selection inputs from a player (network or AI)."""
        logging.info(f"[Session {self.game_id}] Received action from player {account_id}: {action_data}")

        player = self.players.get(account_id)
        if (client_handler is not None and isinstance(player, NetworkPlayer)
                and player.client_handler is not client_handler):
            logging.info(
                f"[Session {self.game_id}] Ignoring action from stale socket for "
                f"{account_id}."
            )
            return

        if (not self._connection_resumed.is_set()
                and account_id not in self._restoring_offers
                and not isinstance(player, AIPlayer)):
            logging.info(
                f"[Session {self.game_id}] Ignoring action from {account_id} while "
                "gameplay is paused for reconnection."
            )
            return
        
        # Resolve any active inline choice first
        if player and player.pending_choice_future and not player.pending_choice_future.done():
            player.pending_choice_future.set_result(action_data)
            return

        # TODO(bratah123): Feed selection into Game Engine rules to proceed turn sequence.
        pass

    async def mark_player_ready(self, account_id: str, client_handler=None):
        """Marks a player as ready and broadcasts SerializedGameState once both players are ready."""
        logging.info(f"[Session {self.game_id}] Player {account_id} reported ready.")

        player = self.players.get(account_id)
        if (client_handler is not None and isinstance(player, NetworkPlayer)
                and player.client_handler is not client_handler):
            logging.info(
                f"[Session {self.game_id}] Ignoring PlayerReady from stale socket "
                f"for {account_id}."
            )
            return

        # A reconnecting client installs its own snapshot after initial dispatch.
        if account_id in self._reconnecting:
            if not self._state_dispatched:
                self._reconnecting.discard(account_id)
                self._cancel_reconnect_grace(account_id)
                self.ready_players.add(account_id)
                await self._dispatch_initial_state_if_ready()
                return
            await self._resend_state_to(account_id)
            return

        self.ready_players.add(account_id)
        await self._dispatch_initial_state_if_ready()

    async def _dispatch_initial_state_if_ready(self):
        """Sends the first snapshot after every network scene is ready."""
        if self._state_dispatched:
            return
        network_ids = set(self._network_players())
        if (self._disconnected or self._reconnecting
                or not network_ids.issubset(self.ready_players)):
            return
        self._state_dispatched = True
        logging.info(
            f"[Session {self.game_id}] All network players ready. "
            "Dispatched SerializedGameState."
        )
        await self.send_serialized_game_state()
        self._resync_players.clear()
        self._resync_ready.clear()
        self._resync_inflight.clear()
        self._offers_to_restore.clear()
        self._restoring_offers.clear()
        self._connection_pause_event = asyncio.Event()
        self._connection_resumed.set()
        self.gameplay_task = self._spawn(self.run_gameplay_sequence())

    async def _wait_for_connection_resume(self):
        """Parks gameplay while any network player is disconnected."""
        if not self._connection_resumed.is_set():
            self._mark_prompt_checkpoint()
        try:
            await self._connection_resumed.wait()
        finally:
            self._leave_prompt_checkpoint()
        if self.game_phase == GamePhase.GAME_OVER:
            raise GameOver()

    def _network_players(self) -> Dict[str, NetworkPlayer]:
        return {
            pid: player for pid, player in self.players.items()
            if isinstance(player, NetworkPlayer)
        }

    def _pause_prompt_envelope(self, prompt_text: str) -> Dict[str, Any]:
        return self._sequence_envelope(
            EMPTY_SEQUENCE_ID,
            self._build_msg(
                OutboundMsg.PAUSE_ON_PROMPT_EFFECT.value,
                {
                    "gameID": self.game_id,
                    "prompt": {"id": prompt_text},
                    "buttonText": None,
                    "doPause": False,
                },
            ),
        )

    def _close_pause_prompt_envelope(self) -> Dict[str, Any]:
        return self._sequence_envelope(
            EMPTY_SEQUENCE_ID,
            self._build_msg(
                OutboundMsg.CLOSE_PAUSE_ON_PROMPT_EFFECT.value,
                {"gameID": self.game_id},
            ),
        )

    def _connection_wait_text(self) -> str:
        return (
            f"Opponent disconnected. Waiting up to {RECONNECT_GRACE_SECONDS} "
            "seconds for them to reconnect."
        )

    @staticmethod
    def _offer_for_replay(offer):
        """Copies an offer and restarts its client-side expiration clock."""
        name, value, flags = offer
        replay_value = copy.deepcopy(value)
        selection_value = replay_value
        if name == OutboundMsg.SEQUENCE_MESSAGE.value:
            selection_value = (replay_value.get("msg") or {}).get("value")
        if (isinstance(selection_value, dict)
                and "startingTimestamp" in selection_value):
            selection_value["startingTimestamp"] = int(time.time() * 1000)
        return name, replay_value, flags

    def _connection_pause_stale(self, subject_id: str, epoch: int) -> bool:
        return (self.game_phase == GamePhase.GAME_OVER
                or epoch != self._resync_epoch
                or subject_id not in self._disconnected)

    async def _show_connection_pause(self, subject_id: str, epoch: int):
        """Ends live offers and shows a non-modal reconnect banner."""
        if not self._state_dispatched:
            return
        # Place reconnect control only at an authoritative checkpoint.
        await self._state_checkpoint.wait()
        settle_remaining = RECONNECT_SEQUENCE_SETTLE_SECONDS - (
            time.monotonic() - self._last_sequence_sent_at
        )
        if settle_remaining > 0:
            await self.choreo_pause(settle_remaining)
        force_ended = False
        async with self._wire_lock:
            if self._connection_pause_stale(subject_id, epoch):
                return
            for pid, viewer in self._network_players().items():
                if pid == subject_id or not viewer.connected:
                    continue
                future = viewer.pending_choice_future
                if (viewer._pending_offer is not None and future is not None
                        and not future.done()):
                    await viewer.send_packet(
                        OutboundMsg.FORCE_SELECTION_FINISHED.value, {}
                    )
                    self._offers_to_restore.add(pid)
                    force_ended = True
        if force_ended:
            # m.d ends by wiping the prompt override the banner sets; a banner
            # sent before it finishes is erased a frame later.
            await self.choreo_pause(FORCE_SELECTION_SETTLE_SECONDS)
        async with self._wire_lock:
            if self._connection_pause_stale(subject_id, epoch):
                return
            for pid, viewer in self._network_players().items():
                if pid == subject_id or not viewer.connected:
                    continue
                await viewer.send_packet(
                    OutboundMsg.SEQUENCE_MESSAGE.value,
                    self._pause_prompt_envelope(self._connection_wait_text()),
                )

    def _cancel_reconnect_grace(self, account_id: str):
        task = self._grace_tasks.pop(account_id, None)
        if task is not None and not task.done():
            task.cancel()

    def _arm_reconnect_grace(self, account_id: str):
        self._cancel_reconnect_grace(account_id)
        self._grace_tasks[account_id] = self._spawn(
            self._disconnect_grace(account_id)
        )

    async def on_player_disconnect(self, account_id: str, client_handler=None):
        """Detaches a player's socket without ending the game; starts the grace timer.

        Stale socket teardown is ignored so it cannot detach a newer reconnect.
        """
        player = self.players.get(account_id)
        if not isinstance(player, NetworkPlayer):
            return
        if self.game_phase == GamePhase.GAME_OVER:
            return
        if client_handler is not None and player.client_handler is not client_handler:
            logging.info(
                f"[Session {self.game_id}] Ignoring stale disconnect for {account_id}."
            )
            return
        if player.client_handler is None and account_id in self._disconnected:
            return
        was_resumed = self._connection_resumed.is_set()
        if was_resumed:
            self._resync_players.clear()
            self._resync_ready.clear()
            self._resync_inflight.clear()
            self._offers_to_restore.clear()
            self._restoring_offers.clear()
        if not self._state_dispatched:
            self.ready_players.discard(account_id)
        # Duplicate teardown was handled above; this is a new reconnect epoch.
        already_notified = account_id in self._disconnected
        logging.info(
            f"[Session {self.game_id}] Player {account_id} disconnected - detaching "
            f"(grace {RECONNECT_GRACE_SECONDS}s, already_notified={already_notified})."
        )
        future = player.pending_choice_future
        if (player._pending_offer is not None and future is not None
                and not future.done()):
            # This offer vanished with the disconnected client's scene.
            self._offers_to_restore.add(account_id)
        player.client_handler = None
        self._reconnecting.discard(account_id)
        self._connection_resumed.clear()
        self._connection_pause_event.set()
        self._disconnected.add(account_id)
        self._resync_epoch += 1
        epoch = self._resync_epoch
        self._resync_players.add(account_id)
        self._resync_ready.discard(account_id)
        self._resync_inflight.pop(account_id, None)
        self._restoring_offers.discard(account_id)
        self._arm_reconnect_grace(account_id)
        logging.info(f"[Session {self.game_id}] Pausing play for disconnect of {account_id}.")
        self._spawn(self._show_connection_pause(account_id, epoch))

    async def _disconnect_grace(self, account_id: str):
        """Awards the game to the connected opponent if the player never returns."""
        try:
            await asyncio.sleep(RECONNECT_GRACE_SECONDS)
        except asyncio.CancelledError:
            return
        self._grace_tasks.pop(account_id, None)
        player = self.players.get(account_id)
        still_pending = (
            account_id in self._disconnected or account_id in self._reconnecting
        )
        if player is None or not still_pending or self.game_phase == GamePhase.GAME_OVER:
            return
        logging.info(
            f"[Session {self.game_id}] Reconnect grace expired for {account_id}; "
            f"resolving game."
        )
        opponent_id = self._opponent_id(account_id)
        opponent = self.players.get(opponent_id)
        if isinstance(opponent, NetworkPlayer) and getattr(opponent, "connected", False):
            # Concede on the absent player's behalf: awards the opponent the win.
            await self.concede(account_id)
        else:
            # No connected human to award (both gone / AI opponent): tear down.
            from .manager import GameSessionManager
            GameSessionManager().remove_session(self.game_id)

    async def reconnect_player(self, client_handler, account_id: str):
        """Rebinds one socket and starts that client's native scene rebuild."""
        player = self.players.get(account_id)
        if not isinstance(player, NetworkPlayer):
            return
        if not getattr(client_handler, "running", False):
            logging.info(
                f"[Session {self.game_id}] Ignoring reconnect from closed socket "
                f"for {account_id}."
            )
            return
        if (player.client_handler is client_handler and player.connected
                and account_id not in self._reconnecting):
            logging.info(
                f"[Session {self.game_id}] Ignoring duplicate reconnect for {account_id}."
            )
            return
        if (player.client_handler is client_handler
                and account_id in self._reconnecting):
            logging.info(
                f"[Session {self.game_id}] Reconnect already loading for {account_id}."
            )
            return
        logging.info(f"[Session {self.game_id}] Player {account_id} reconnecting.")
        if player.client_handler is not client_handler:
            self._reconnecting.discard(account_id)
            self._resync_inflight.pop(account_id, None)
            self._resync_ready.discard(account_id)
            self._restoring_offers.discard(account_id)
        player.client_handler = client_handler
        self._disconnected.discard(account_id)
        self._connection_resumed.clear()
        self._connection_pause_event.set()
        self._resync_players.add(account_id)
        self._reconnecting.add(account_id)
        self._arm_reconnect_grace(account_id)
        async with self._wire_lock:
            await player.send_packet(
                OutboundMsg.MATCH_FOUND.value,
                self._build_match_found_payload(reconnecting=True),
            )
        logging.info(
            f"[Session {self.game_id}] Reconnect epoch {self._resync_epoch} is "
            f"rebuilding playmat for {account_id}."
        )

    async def _resend_state_to(self, account_id: str):
        """Installs one reconnect snapshot and resumes after all returnees load."""
        player = self.players.get(account_id)
        if (not isinstance(player, NetworkPlayer) or not player.connected
                or account_id not in self._reconnecting
                or account_id in self._resync_inflight):
            return
        reconnect_handler = player.client_handler
        inflight_token = object()
        self._resync_inflight[account_id] = inflight_token
        try:
            await self._state_checkpoint.wait()
            if (not player.connected or player.client_handler is not reconnect_handler
                    or account_id not in self._reconnecting):
                return
            await self.send_serialized_game_state(only_player_id=account_id)
            await self.choreo_pause(0.5)
            if (not player.connected or player.client_handler is not reconnect_handler
                    or account_id not in self._reconnecting):
                return
            other_returnees = self._reconnecting - {account_id}
            if self._disconnected or other_returnees:
                wait_text = (
                    self._connection_wait_text() if self._disconnected
                    else "Synchronizing the other player. Please wait."
                )
                await self._send_pause_prompt(player, wait_text, remember=False)
        except Exception as e:
            logging.exception(
                f"[Session {self.game_id}] Error resyncing state to reconnected {account_id}: {e}"
            )
            return
        finally:
            if self._resync_inflight.get(account_id) is inflight_token:
                self._resync_inflight.pop(account_id, None)
        if (not player.connected or player.client_handler is not reconnect_handler
                or account_id not in self._reconnecting):
            return
        self._reconnecting.discard(account_id)
        self._cancel_reconnect_grace(account_id)
        self._resync_ready.add(account_id)
        if (self._resync_players
                and self._resync_players.issubset(self._resync_ready)
                and not self._reconnecting and not self._disconnected):
            await self._resume_reconnect_cycle(self._resync_epoch)

    async def _resume_reconnect_cycle(self, epoch: int):
        """Clears wait banners and restores only unresolved real offers."""
        if (epoch != self._resync_epoch or self._disconnected
                or self._reconnecting
                or not self._resync_players.issubset(self._resync_ready)):
            return
        try:
            async with self._wire_lock:
                for pid, player in self._network_players().items():
                    if epoch != self._resync_epoch or not player.connected:
                        return
                    await player.send_packet(
                        OutboundMsg.SEQUENCE_MESSAGE.value,
                        self._close_pause_prompt_envelope(),
                    )
                    offer = player._pending_offer
                    future = player.pending_choice_future
                    if (pid in self._offers_to_restore and offer is not None
                            and future is not None and not future.done()):
                        self._restoring_offers.add(pid)
                        name, value, flags = self._offer_for_replay(offer)
                        await player.send_packet(name, value, flags)
                        logging.info(
                            f"[Session {self.game_id}] Restored pending offer for {pid}."
                        )
                    prompt_text = self._pause_prompts.get(pid)
                    if prompt_text is not None:
                        await player.send_packet(
                            OutboundMsg.SEQUENCE_MESSAGE.value,
                            self._pause_prompt_envelope(prompt_text),
                        )
        except Exception:
            self._restoring_offers.clear()
            raise
        if (epoch != self._resync_epoch or self._disconnected
                or self._reconnecting
                or not self._resync_players.issubset(self._resync_ready)):
            self._restoring_offers.clear()
            return
        self._resync_players.clear()
        self._resync_ready.clear()
        self._offers_to_restore.clear()
        self._connection_pause_event = asyncio.Event()
        self._connection_resumed.set()
        self._restoring_offers.clear()
        logging.info(f"[Session {self.game_id}] Reconnect epoch {epoch} resumed play.")

    def _crash_fallback_winner(self):
        """Picks a winner for a crash-abort ending: prefer the non-acting player,
        then any connected player, then any player id. None only if no players."""
        active = getattr(self.turn_state, "active_player_id", None)
        if active is not None:
            opp = self._opponent_id(active)
            if opp in self.players:
                return opp
        for pid, player in self.players.items():
            if isinstance(player, NetworkPlayer) and player.connected:
                return pid
        return next(iter(self.players), None)

    async def run_gameplay_sequence(self):
        """Sequential gameplay workflow starting from the pre-game coin flip."""
        try:
            for phase in (
                self.run_pregame_coin_flip,
                self.run_setup_phase,
                self.run_mulligan_phase,
            ):
                await self._wait_for_connection_resume()
                await self._run_state_unit(phase())
            await self._wait_for_connection_resume()
            await self.run_placement_phase()
            await self.run_turn_loop()
        except GameOver:
            logging.info(f"[Session {self.game_id}] Gameplay sequence finished (game over).")
        except Exception as e:
            logging.exception(f"[Session {self.game_id}] Error in gameplay sequence: {e}")
            # A card-effect crash must not strand both clients on a dead playmat with
            # no EOG dialog. Best-effort structured ending: award the non-acting side
            # (or either connected player) so both scenes receive GameCompletedMessage.
            if self.game_phase != GamePhase.GAME_OVER:
                try:
                    winner = self._crash_fallback_winner()
                    if winner is not None:
                        await self.end_game(winner, "A game error occurred.")
                except GameOver:
                    pass
                except Exception as inner:
                    logging.error(f"[Session {self.game_id}] Best-effort end_game failed: {inner}")
        finally:
            from spirit.game.session.manager import GameSessionManager  # circular-import guard
            GameSessionManager().remove_session(self.game_id)

    def _entity_introduced_msg(self, card) -> Dict[str, Any]:
        """Builds an EntityIntroduced game message (reveals a card's identity).

        Cards serialize un-introduced (attributes=null) in every hidden zone,
        including the owner's own deck and prize pile; this message is how a
        viewer legally learns a card's face (e.g. the owner on draw).
        """
        return self._build_msg(
            OutboundMsg.ENTITY_INTRODUCED.value,
            {
                "gameID": self.game_id,
                "entityID": card.entity_id,
                "entityName": card.get_entity_name(),
                "attributeMap": card.serialize_attributes(),
            },
        )

    def _entity_moved_msg(
        self,
        entity_id: str,
        destination_id: str,
        position: int,
        *,
        stamp_slot: bool = True,
    ) -> Dict[str, Any]:
        """Builds an EntityMoved game message.

        ``stamp_slot=False`` is reserved for visual-only intermediate moves:
        the client may briefly park a card in another area while the server's
        authoritative tree already contains the card at its final destination.
        """
        entity = self.board_state.get_entity(entity_id)
        if entity is not None and stamp_slot:
            # Mirror the client: every EntityMoved stamps A.m = positionInParent.
            entity.board_slot = position
        destination = self.board_state.get_entity(destination_id)
        if isinstance(destination, CompositePokemonEntity):
            # A LEGEND's halves take server child slots but are not client
            # attachments: an attachment's client position skips them.
            position -= sum(isinstance(child, CompositePartEntity)
                            for child in destination.children[:position])
        return self._build_msg(
            OutboundMsg.ENTITY_MOVED.value,
            {
                "gameID": self.game_id,
                "entityID": entity_id,
                "destinationID": destination_id,
                "positionInParent": position,
                "animDuration": MOVE_ANIM_DURATION_MS,
            },
        )

    def _attributes_reset_msg(self, entity_id: str) -> Dict[str, Any]:
        """AttributesReset: re-hides a revealed card (L.U -> ResetAttributes),
        restoring its face-down back after a "look at your Prizes" reveal."""
        return self._build_msg(
            OutboundMsg.ATTRIBUTES_RESET.value,
            {"gameID": self.game_id, "entityID": entity_id},
        )

    def _entity_id_data_effect_msg(self, key: str, entity_id: str) -> Dict[str, Any]:
        """EntityIDDataEffect: a named entity parameter read by the bracket's executor."""
        return self._build_msg(
            OutboundMsg.ENTITY_ID_DATA_EFFECT.value,
            {"gameID": self.game_id, "key": key, "value": entity_id},
        )

    def _condition_attr_msg(self, pokemon) -> Dict[str, Any]:
        """AttributeModified carrying the entity's FULL Special Conditions
        array; the Add/RemoveSpecialCondition executors diff it themselves."""
        conditions = pokemon.get_attribute(AttrID.SPECIAL_CONDITIONS) or []
        return self._build_msg(
            OutboundMsg.ATTRIBUTE_MODIFIED.value,
            {
                "gameID": self.game_id,
                "entityID": pokemon.entity_id,
                "attribute": {
                    "name": AttrID.SPECIAL_CONDITIONS.value,
                    "value": conditions,
                    "originalValue": conditions,
                    "modValue": None,
                },
            },
        )

    def clear_condition_state(self, entity_id: str):
        """Pops ALL per-entity Special Condition bookkeeping (sleep/poison/
        paralysis maps); call wherever the conditions array is wiped wholesale
        (KO, leaving play, switching out of Active)."""
        self.sleep_checkup_coins.pop(entity_id, None)
        self.poison_counters.pop(entity_id, None)
        self.paralyzed_since.pop(entity_id, None)
        self.confusion_counters.pop(entity_id, None)

    async def _carry_poison(self, pokemon, counters: int = 1):
        """Re-marks `pokemon` Poisoned (same counters per checkup) after an
        evolve/devolve wiped its conditions (Muk's Poison Sack)."""
        conditions = list(pokemon.get_attribute(AttrID.SPECIAL_CONDITIONS) or [])
        name = CLIENT_SPECIAL_CONDITION_NAMES[SpecialConditions.POISONED]
        if name not in conditions:
            pokemon.set_attribute(AttrID.SPECIAL_CONDITIONS, conditions + [name])
        if counters != 1:
            self.poison_counters[pokemon.entity_id] = counters
        await self.send_game_sequence(
            list(self.players.values()), GameSequence.ADD_SPECIAL_CONDITION,
            [self._entity_id_data_effect_msg("Target", pokemon.entity_id),
             self._condition_attr_msg(pokemon)],
        )

    def _condition_snapshot(self, pokemon):
        """A Pokemon's Special Conditions with their bookkeeping, for an
        evolve/devolve that keeps them all (Sea of Nothingness)."""
        eid = pokemon.entity_id
        return (list(pokemon.get_attribute(AttrID.SPECIAL_CONDITIONS) or []),
                self.sleep_checkup_coins.get(eid), self.poison_counters.get(eid),
                self.paralyzed_since.get(eid))

    async def _carry_conditions(self, pokemon, snapshot):
        """Re-marks `pokemon` with every Special Condition of `snapshot`
        after an evolve/devolve wiped them (Sea of Nothingness)."""
        conditions, sleep_coins, poison_count, paralyzed_since = snapshot
        # The new card's own immunity still cures (official Q&A: Dachsbun's
        # Ability recovers a Burn, Grumpig's Own Tempo a Confusion).
        by_name = {v: k for k, v in CLIENT_SPECIAL_CONDITION_NAMES.items()}
        conditions = [c for c in conditions
                      if c not in by_name
                      or not conditions_blocked(self.board_state, pokemon, by_name[c])]
        if not conditions:
            return
        if CLIENT_SPECIAL_CONDITION_NAMES[SpecialConditions.ASLEEP] not in conditions:
            sleep_coins = None
        if CLIENT_SPECIAL_CONDITION_NAMES[SpecialConditions.POISONED] not in conditions:
            poison_count = None
        if CLIENT_SPECIAL_CONDITION_NAMES[SpecialConditions.PARALYZED] not in conditions:
            paralyzed_since = None
        pokemon.set_attribute(AttrID.SPECIAL_CONDITIONS, list(conditions))
        eid = pokemon.entity_id
        if sleep_coins is not None:
            self.sleep_checkup_coins[eid] = sleep_coins
        if poison_count is not None:
            self.poison_counters[eid] = poison_count
        if paralyzed_since is not None:
            self.paralyzed_since[eid] = paralyzed_since
        await self.send_game_sequence(
            list(self.players.values()), GameSequence.ADD_SPECIAL_CONDITION,
            [self._entity_id_data_effect_msg("Target", pokemon.entity_id),
             self._condition_attr_msg(pokemon)],
        )

    async def _carry_confusion(self, pokemon):
        """Re-marks `pokemon` Confused after an evolve/devolve wiped its
        conditions (Dizzying Valley)."""
        conditions = list(pokemon.get_attribute(AttrID.SPECIAL_CONDITIONS) or [])
        name = CLIENT_SPECIAL_CONDITION_NAMES[SpecialConditions.CONFUSED]
        if name in conditions:
            return
        pokemon.set_attribute(AttrID.SPECIAL_CONDITIONS, conditions + [name])
        await self.send_game_sequence(
            list(self.players.values()), GameSequence.ADD_SPECIAL_CONDITION,
            [self._entity_id_data_effect_msg("Target", pokemon.entity_id),
             self._condition_attr_msg(pokemon)],
        )

    @staticmethod
    def revert_acting_energy(card):
        """Takes a Pokemon card's Energy guise off (EffectContext.
        attach_as_energy put it on): a Pokemon card again. The client still
        holds it as an Energy entity until reintroduce_former_energy."""
        card.acts_as_energy = False
        card.set_attribute(AttrID.CARD_TYPE, CardType.POKEMON.value)
        card.set_attribute(AttrID.ENERGY_INFO, None)
        card.set_attribute(AttrID.IS_SPECIAL_ENERGY, False)

    async def reintroduce_former_energy(self):
        """Re-introduces each Pokemon card that has stopped being an Energy
        (it left play) to every viewer who can see its face, so the client
        takes the Pokemon entity name and CARD_TYPE back: otherwise a
        Charjabug discarded by Electricannon would still drag from the
        hand as an Energy. A viewer it is hidden from learns it on its
        next intro (draw, play) anyway."""
        for entity_id in list(self.acting_energy_ids):
            card = self.board_state.get_entity(entity_id)
            if card is not None and getattr(card, "acts_as_energy", False):
                continue
            self.acting_energy_ids.discard(entity_id)
            if card is None:
                continue
            viewers = [player for pid, player in self._unique_recipients()
                       if not card.is_hidden_from(pid)]
            if viewers:
                await self.send_game_sequence(
                    viewers, GameSequence.SERIAL_SEQUENCE.value,
                    [self._entity_introduced_msg(card)])

    def clear_pokemon_effects(self, pokemon) -> bool:
        """Wipes every effect that ends when a Pokemon leaves the Active spot
        or play entirely: Special Conditions (attr + bookkeeping), attack and
        retreat locks, temporary passives, and entity-keyed history stamps.
        Returns True iff it had any Special Conditions."""
        had_conditions = bool(pokemon.get_attribute(AttrID.SPECIAL_CONDITIONS))
        pokemon.set_attribute(AttrID.SPECIAL_CONDITIONS, [])
        self.clear_condition_state(pokemon.entity_id)
        # A BREAK Evolution leaving play hands back the stats it took over.
        if pokemon.get_attribute(AttrID.STAGE) == PokemonStage.BREAK.value:
            for attr in self._BREAK_RETAINED_ATTRS:
                if attr.value in pokemon.attribute_originals:
                    pokemon.set_attribute(attr, pokemon.attribute_originals[attr.value])
        # A Pokemon card that was attached "as a Special Energy card"
        # (Buzzap Thunder) is a Pokemon card again once it leaves play.
        if getattr(pokemon, "acts_as_energy", False):
            self.revert_acting_energy(pokemon)
        # A Pokemon card attached "as a Pokemon Tool" (Wonder Lock) is a
        # Pokemon card again once it leaves the Pokemon it rode.
        if getattr(pokemon, "acts_as_tool", False):
            pokemon.acts_as_tool = False
            pokemon.discard_at_opponents_turn_end = False
            pokemon.set_attribute(AttrID.TRAINER_TYPE, None)
        entity_id = pokemon.entity_id
        state = self.turn_state
        for key in [k for k in state.attack_locks if k[0] == entity_id]:
            state.attack_locks.pop(key, None)
        state.retreat_locks.pop(entity_id, None)
        # "At the end of your opponent's next turn, the DEFENDING Pokemon
        # will be Knocked Out" (Pale Moon-GX): an effect of an attack on the
        # Defending Pokemon, so leaving the Active Spot takes it off the
        # schedule -- a retreat or a switch saves the Pokemon for good.
        state.scheduled_knockouts.pop(entity_id, None)
        state.scheduled_counters.pop(entity_id, None)
        state.attach_restrictions.pop(entity_id, None)
        state.attack_flip_checks.pop(entity_id, None)
        state.ignore_target_effects_entities.discard(entity_id)
        for entity_map in (state.damage_taken, state.damage_taken_last_turn,
                           state.became_active_turn):
            entity_map.pop(entity_id, None)
        # retreated_entities is deliberately kept: the retreat executor stamps
        # it right after calling this on the retreating Pokemon.
        for entity_set in (state.healed_entities, state.healed_entities_last_turn,
                           state.turn_draw_entity_ids,
                           state.turn_draw_entity_ids_last_turn):
            entity_set.discard(entity_id)
        self.board_state.temporary_passives = [
            tp for tp in self.board_state.temporary_passives
            if tp.carrier_entity_id != entity_id
        ]
        return had_conditions

    def reset_pokemon_damage(self, pokemon) -> None:
        """A Pokemon leaving PLAY (to hand/deck/discard/lost zone) becomes a
        fresh card: restore HP to the printed max so no damage counters survive
        to be re-rendered or replayed. NOT for leave-Active moves (retreat/
        switch keep their damage)."""
        printed_max = pokemon.attribute_originals.get(
            AttrID.HP.value, pokemon.get_attribute(AttrID.HP, 0)
        )
        pokemon.set_attribute(AttrID.HP, printed_max)
        self._effective_max_seen.pop(pokemon.entity_id, None)

    def reset_ability_usage(self, pokemon) -> None:
        """A Pokemon leaving PLAY becomes a fresh card: its once-per-turn
        ability usage resets, so a replay (Scoop Up Net) can use it again.
        NOT for leave-Active moves (a retreated Pokemon keeps its usage);
        shared_once_per_turn is a per-turn cap and is intentionally untouched."""
        for key in [k for k in self.turn_state.used_abilities
                    if k[0] == pokemon.entity_id]:
            self.turn_state.used_abilities.discard(key)
        # "Once during your turn, when this Pokemon moves from your Bench to
        # the Active Spot" (Iron Valiant ex) is a new Pokemon's once, too:
        # scooped up (Scoop Up Cyclone), benched again and moved up, it fires.
        self.turn_state.on_move_to_active_fired.discard(pokemon.entity_id)

    def _remove_single_condition(self, pokemon, condition: SpecialConditions) -> Dict[str, Any]:
        """Removes exactly one Special Condition (sleep wake, burn cure,
        paralysis auto-cure); other conditions (Poisoned stacks with
        everything) are left untouched. Returns the AttributeModified msg."""
        name = CLIENT_SPECIAL_CONDITION_NAMES[condition]
        remaining = [c for c in (pokemon.get_attribute(AttrID.SPECIAL_CONDITIONS) or [])
                     if c != name]
        pokemon.set_attribute(AttrID.SPECIAL_CONDITIONS, remaining)
        if condition == SpecialConditions.ASLEEP:
            self.sleep_checkup_coins.pop(pokemon.entity_id, None)
        elif condition == SpecialConditions.PARALYZED:
            self.paralyzed_since.pop(pokemon.entity_id, None)
        elif condition == SpecialConditions.POISONED:
            self.poison_counters.pop(pokemon.entity_id, None)
        return self._condition_attr_msg(pokemon)

    def _place_damage_effect_msg(self, target_id: str, amount: int) -> Dict[str, Any]:
        """PlaceDamageEffect: raw damage counters (Poison/Burn checkup ticks,
        Confusion self-hit) -- no W/R, no passive pipeline."""
        return self._build_msg(
            OutboundMsg.PLACE_DAMAGE_EFFECT.value,
            {
                "gameID": self.game_id,
                "destinationID": target_id,
                "originID": None,
                "amount": amount,
                "abilityName": None,
            },
        )

    def _hp_attribute_msg(self, pokemon) -> Dict[str, Any]:
        """AttributeModified for attr 200490 (HP): value=remaining, originalValue=max."""
        return self._build_msg(
            OutboundMsg.ATTRIBUTE_MODIFIED.value,
            {
                "gameID": self.game_id,
                "entityID": pokemon.entity_id,
                "attribute": {
                    "name": AttrID.HP.value,
                    "value": pokemon.get_attribute(AttrID.HP, 0),
                    "originalValue": effective_max_hp(self.board_state, pokemon),
                    "modValue": None,
                },
            },
        )

    async def _apply_raw_damage(self, pokemon, amount: int, bracket: str) -> bool:
        """Lowers HP by `amount` bypassing compute_damage entirely (damage
        counters, not attack damage); sends the bracket. Returns True if this
        would knock it out (the caller resolves the KO after any pacing sleep,
        matching the order the client's KO check needs: bracket, then pacing,
        then the knockout)."""
        current = pokemon.get_attribute(AttrID.HP, 0)
        remaining = max(0, current - amount)
        pokemon.set_attribute(AttrID.HP, remaining)
        await self.send_game_sequence(
            list(self.players.values()), bracket,
            [self._place_damage_effect_msg(pokemon.entity_id, amount),
             self._hp_attribute_msg(pokemon)],
        )
        return remaining <= 0

    async def _resolve_raw_knockout(self, pokemon):
        """Resolves a knockout caused by raw damage (poison/burn/confusion).
        During the Pokemon Checkup it is held, so every Checkup Knock Out
        resolves together (see _flush_checkup_knockouts)."""
        pending = getattr(self, "_checkup_knockouts", None)
        if pending is not None:
            if pokemon not in pending:
                pending.append(pokemon)
            return
        await self._resolve_raw_knockouts([pokemon])

    async def _resolve_raw_knockouts(self, pokemons):
        """Resolves several raw-damage Knock Outs as one, simultaneous set."""
        pokemons = [p for p in pokemons if p.parent is not None]
        if not pokemons:
            return
        ctx = EffectContext(self, pokemons[0].owning_player_id or "", pokemons[0], None)
        ctx.knockouts.extend(pokemons)
        await self.resolve_knockouts(ctx)

    async def _flush_checkup_knockouts(self):
        """Resolves the Knock Outs held during the Pokemon Checkup together."""
        pending = getattr(self, "_checkup_knockouts", None)
        if pending:
            self._checkup_knockouts = []
            await self._resolve_raw_knockouts(pending)

    def _next_turn_player_id(self) -> Optional[str]:
        """The player who takes the next turn: the opponent of the turn
        player (between turns too), or the turn player again before an
        extra turn."""
        active = self.turn_state.active_player_id
        if active not in self.players:
            return None
        if self.extra_turn_pending and not getattr(self, "_in_pokemon_checkup", False):
            return active
        return self._opponent_id(active)

    def _promotion_order(self, player_ids):
        """Both Active Spots emptied at once: the player who takes the next
        turn puts their new Active Pokemon into play first."""
        nxt = self._next_turn_player_id()
        return sorted(player_ids, key=lambda pid: pid != nxt)

    async def _broadcast_attack_sources(self, entity_ids: List[str]):
        """Points the playmat's attack-source attribute at the acting entities.

        The client's Attack executor dereferences element [0] unconditionally,
        so this must be broadcast before any Attack bracket."""
        self.board_state.playmat.set_attribute(AttrID.ATTACK_SOURCES, entity_ids)
        envelope = self._sequence_envelope(
            EMPTY_SEQUENCE_ID,
            self._build_msg(
                OutboundMsg.ATTRIBUTE_MODIFIED.value,
                {
                    "gameID": self.game_id,
                    "entityID": self.board_state.playmat.entity_id,
                    "attribute": {
                        "name": AttrID.ATTACK_SOURCES.value,
                        "value": entity_ids,
                        "originalValue": entity_ids,
                        "modValue": None,
                    },
                },
            ),
        )
        await self.broadcast_packet(OutboundMsg.SEQUENCE_MESSAGE.value, envelope)

    def _reveal_card_msg(self, entity_id: str, return_to_origin: bool) -> Dict[str, Any]:
        """RevealCardToAllEffect: shows the card large to non-owner viewers."""
        return self._build_msg(
            OutboundMsg.REVEAL_CARD_TO_ALL_EFFECT.value,
            {
                "gameID": self.game_id,
                "entityID": entity_id,
                "Return": return_to_origin,
                "alwaysReveal": False,
            },
        )

    def _turn_order(self) -> List[str]:
        """Player IDs with the first player first, so draws/prizes animate in turn order."""
        ids = list(self.players.keys())
        if self.first_player_id and self.first_player_id in ids:
            ids = [self.first_player_id] + [pid for pid in ids if pid != self.first_player_id]
        return ids

    def _opponent_id(self, player_id: str) -> str:
        """The other player's account ID."""
        return next(pid for pid in self.players.keys() if pid != player_id)

    def _next_selection_counter(self, player_id: str) -> int:
        """Monotonic per-player counter stamped on each selection offer."""
        self._selection_counters[player_id] = self._selection_counters.get(player_id, 2) + 1
        return self._selection_counters[player_id]

    async def prompt_player_choice(
        self,
        player_id: str,
        prompt: str,
        buttons: List[str],
        sort_type: str = "",
    ) -> int:
        """Shows a button dialog (CustomChoiceRequired) and returns the picked index.

        AI players always pick the first button.
        """
        player = self.players[player_id]
        if isinstance(player, AIPlayer):
            return await player.brain.choose_button(self, player_id, prompt, buttons, default=0)
        counter = self._next_selection_counter(player_id)
        choice_data = await self.prompt_selection_message(
            player,
            OutboundMsg.CUSTOM_CHOICE_REQUIRED.value,
            {
                "gameID": self.game_id,
                "counter": counter,
                "prompt": {"id": prompt},
                "offerLength": 0,
                "startingTimestamp": int(time.time() * 1000),
                "sortType": sort_type,
                "buttons": [{"id": button} for button in buttons],
                "sourceEntity": None,
                "kind": "",
            },
            expected_counter=counter,
        )
        selection = choice_data.get("selection")
        return selection if isinstance(selection, int) else 0

    async def prompt_card_chooser(
        self,
        player_id: str,
        source_entity_id: str,
        cards: List[Any],
        count: int,
        minimum: Optional[int] = None,
        prompt: str = "Choose a card",
        ordered: bool = False,
        display_cards: Optional[List[Any]] = None,
        slot_prompt: str = "",
    ) -> List[str]:
        """Full-screen card browser (SelectionRevealArea): the player picks up
        to `count` of `cards`; returns the picked entity IDs in pick order.

        minimum=None means "exactly count" (auto-reduced when fewer cards
        exist); minimum=0 makes the pick optional. Card faces ride the offer's
        revealEntities inline, so hidden-zone (deck) cards need no prior
        EntityIntroduced and re-hide when the browser closes. display_cards
        (superset of cards, e.g. the whole deck) all show in the carousel;
        only `cards` are selectable and the client sorts them first.
        slot_prompt renders under the empty pick slot ("Choose a Basic
        Pokemon to put into your hand."); empty = a bare slot.
        """
        player = self.players[player_id]
        valid = [c.entity_id for c in cards]
        display = {c.entity_id: c for c in cards}
        for c in display_cards or []:
            display.setdefault(c.entity_id, c)
        if not display or count <= 0:
            return []
        if isinstance(player, AIPlayer):
            return await player.brain.pick_cards(
                self, player_id, source_entity_id, cards, count, minimum, prompt,
                display_cards, default=valid[:count])

        # Clamp to the pickable set: a look-at/search with no (or few) matches
        # still shows the browser, Done enabled once every match is taken.
        min_to_select = min(count if minimum is None else minimum, len(valid))
        forced = min_to_select > 0
        # The browser DISPLAYS revealEntities' keys; selectability comes from
        # selections[0].validTargets (constraints are read from selections[0],
        # NOT the outer object). The outer targetPrompt is the panel header.
        inner = {
            "name": SelectionKind.ENTITY_LIST.value,
            "selected": True,
            # Must be non-null: UpdateSlotCounts derefs every selection's
            # targetPrompt.DisplayText (null NREs out of Initialize -> blank
            # Show Playmat + soft-lock); empty id = bare unlabeled slot.
            "targetPrompt": {"id": slot_prompt or ""},
            "validTargets": valid,
            "numberToSelect": count,
            "minimumToSelect": min_to_select,
            "forced": forced,
        }
        reveal_info = {
            "name": SelectionKind.COMPOSITE_REVEAL.value,
            "selected": True,
            "targetPrompt": {"id": prompt},
            "revealEntities": {eid: c.serialize_attributes() for eid, c in display.items()},
            "ordered": ordered,
            "selections": [inner],
            "validTargets": valid,
            "numberToSelect": count,
            "minimumToSelect": min_to_select,
            "forced": forced,
        }
        return await self._run_pick_offer(
            player_id, source_entity_id, reveal_info,
            SelectionKind.COMPOSITE_REVEAL.value,
            valid, count, min(min_to_select, len(valid)), forced,
        )

    async def prompt_card_chooser_groups(
        self,
        player_id: str,
        source_entity_id: str,
        groups: List[Dict[str, Any]],
        prompt: str = "Choose a card",
        display_cards: Optional[List[Any]] = None,
        total: Optional[int] = None,
        any_of: bool = False,
    ) -> List[List[str]]:
        """One browser, one labeled pick slot per group (Irida/Korrina style).

        Each group is {"cards", "count", "minimum", "slot_prompt"}; group card
        lists must be disjoint (the client assigns a pick to the first group
        containing it). Returns the picked entity IDs per group. any_of picks
        from any groups under one global `total` cap (Any-composite browser)
        instead of AND-ing every group's own count.
        """
        player = self.players[player_id]
        display: Dict[str, Any] = {}
        for group in groups:
            for c in group["cards"]:
                display.setdefault(c.entity_id, c)
        valid = list(display.keys())
        for c in display_cards or []:
            display.setdefault(c.entity_id, c)
        total_count = sum(group["count"] for group in groups) if total is None else total
        if not display or total_count <= 0:
            return [[] for _ in groups]
        if isinstance(player, AIPlayer):
            return [[c.entity_id for c in g["cards"][:g["count"]]] for g in groups]

        forced = any(group.get("minimum", 0) > 0 for group in groups)
        kind = SelectionKind.ANY_COMPOSITE_REVEAL.value if any_of \
            else SelectionKind.AND_COMPOSITE_REVEAL.value
        selections = [
            {
                "name": SelectionKind.ENTITY_LIST.value,
                "selected": True,
                "targetPrompt": {"id": group.get("slot_prompt") or ""},
                "validTargets": [c.entity_id for c in group["cards"]],
                "numberToSelect": group["count"],
                "minimumToSelect": group.get("minimum", 0),
                "forced": forced,
            }
            for group in groups
        ]
        # Outer numberToSelect sizes the picked strip (one slot per group when
        # each group's count is 1); minimumToSelect 0 defers the Done gate to
        # the per-group minimums (R.m satisfiedFromInnerSelections...).
        reveal_info = {
            "name": kind,
            "selected": True,
            "targetPrompt": {"id": prompt},
            "revealEntities": {eid: c.serialize_attributes() for eid, c in display.items()},
            "ordered": False,
            "selections": selections,
            "validTargets": valid,
            "numberToSelect": total_count,
            "minimumToSelect": 0,
            "forced": forced,
        }
        min_effective = sum(
            min(group.get("minimum", 0), len(group["cards"])) for group in groups
        )
        picked = await self._run_pick_offer(
            player_id, source_entity_id, reveal_info,
            kind,
            valid, total_count, min_effective, forced,
        )
        by_group: List[List[str]] = [[] for _ in groups]
        group_ids = [{c.entity_id for c in group["cards"]} for group in groups]
        for eid in picked:
            for i, ids in enumerate(group_ids):
                if eid in ids and len(by_group[i]) < groups[i]["count"]:
                    by_group[i].append(eid)
                    break
        return by_group

    def _view_cards_offer_info(self, cards: List[Any], prompt: str) -> Dict[str, Any]:
        """Reveal-browser node with NOTHING selectable (view-only): all faces
        in revealEntities, empty validTargets, minimum 0 so Done is always
        enabled."""
        inner = {
            "name": SelectionKind.ENTITY_LIST.value,
            "selected": True,
            "targetPrompt": {"id": ""},
            "validTargets": [],
            "numberToSelect": 0,
            "minimumToSelect": 0,
            "forced": False,
        }
        return {
            "name": SelectionKind.COMPOSITE_REVEAL.value,
            "selected": True,
            "targetPrompt": {"id": prompt},
            "revealEntities": {c.entity_id: c.serialize_attributes() for c in cards},
            "ordered": False,
            "selections": [inner],
            "validTargets": [],
            "numberToSelect": 0,
            "minimumToSelect": 0,
            "forced": False,
        }

    async def prompt_view_cards(
        self, player_id: str, source_entity_id: str, cards: List[Any],
        prompt: str = "Revealed cards",
    ) -> None:
        """View-only reveal browser (E4 reveal_hand): the viewer looks at the
        cards and clicks Done; nothing is selectable. AI viewers skip.
        needs live client verification: zero-count picked strip."""
        player = self.players.get(player_id)
        if player is None or isinstance(player, AIPlayer) or not cards:
            return
        reveal_info = self._view_cards_offer_info(cards, prompt)
        await self._run_pick_offer(
            player_id, source_entity_id, reveal_info,
            SelectionKind.COMPOSITE_REVEAL.value,
            [], 0, 0, False,
        )

    async def prompt_entity_picker(
        self,
        player_id: str,
        source_entity_id: str,
        cards: List[Any],
        count: int,
        minimum: Optional[int] = None,
        prompt: str = "Choose a card",
    ) -> List[str]:
        """In-place picker: the targets glow green where they sit (hand or
        playmat) instead of opening the reveal browser.

        A plain EntityListTargetInformation kind misses the UI-command factory
        table, so the client falls back to the r.e command and PieHinter glows
        the validTargets in place; the node's own targetPrompt renders as the
        center banner (the root prompt does not).
        """
        player = self.players[player_id]
        valid = [c.entity_id for c in cards]
        if not valid or count <= 0:
            return []
        if isinstance(player, AIPlayer):
            return await player.brain.pick_entities(
                self, player_id, source_entity_id, cards, count, minimum, prompt,
                default=valid[:count])

        min_to_select = count if minimum is None else minimum
        forced = min_to_select > 0
        node = {
            "name": SelectionKind.ENTITY_LIST.value,
            "selected": True,
            "targetPrompt": {"id": prompt},
            "validTargets": valid,
            "numberToSelect": count,
            "minimumToSelect": min_to_select,
            "forced": forced,
        }
        picked = await self._run_pick_offer(
            player_id, source_entity_id, node,
            SelectionKind.ENTITY_LIST.value,
            valid, count, min(min_to_select, len(valid)), forced,
        )
        await self._dismiss_pulled_out_picker_card(player_id)
        return picked

    async def _dismiss_pulled_out_picker_card(self, player_id: str):
        """In-place pick commands (r.e/R.w/d.j) park the targets' holder
        Pokemon in abilitySelectArea with no advance-exit tuck; the
        DismissAbilitySelect executor flies it home (no-op when empty)."""
        viewer = self.players.get(player_id)
        if viewer is not None:
            await self.send_game_sequence(
                [viewer], GameSequence.DISMISS_ABILITY_SELECT, []
            )

    async def prompt_energy_unit_picker(
        self,
        player_id: str,
        source_entity_id: str,
        energies: List[EnergyEntity],
        amount: int,
        prompt: str = "Choose Energy to discard",
    ) -> List[str]:
        """Pick attached Energy cards that provide at least ``amount`` Energy.

        This is deliberately distinct from ``prompt_entity_picker``'s card
        count. The retreat-cost node tallies each selected card's live
        ENERGY_INFO value, so one Double Turbo Energy satisfies an amount of
        two while effects that explicitly count Energy *cards* keep using the
        ordinary entity picker.
        """
        if not energies or amount <= 0:
            return []

        def enough(entity_ids: List[str]) -> bool:
            selected = set(entity_ids)
            return sum(
                energy_provided_count(energy, self.board_state)
                for energy in energies if energy.entity_id in selected
            ) >= amount

        def automatic_payment() -> List[str]:
            # Prefer the fewest physical cards for AI play and malformed-client
            # fallback; any overpayment is the whole selected Energy card.
            picked: List[str] = []
            paid = 0
            for energy in sorted(
                energies,
                key=lambda e: energy_provided_count(e, self.board_state),
                reverse=True,
            ):
                picked.append(energy.entity_id)
                paid += energy_provided_count(energy, self.board_state)
                if paid >= amount:
                    break
            return picked if paid >= amount else []

        player = self.players[player_id]
        if isinstance(player, AIPlayer):
            picked = await player.brain.pick_energy_units(
                self, player_id, source_entity_id, energies, amount, prompt,
                default=automatic_payment())
            return picked if enough(picked) else automatic_payment()

        valid = [energy.entity_id for energy in energies]
        node = {
            "name": SelectionKind.RETREAT_COST_ENTITY_LIST.value,
            "selected": True,
            "targetPrompt": {"id": prompt},
            "validTargets": valid,
            # The pip tray gates Done on valueToSelect. numberToSelect merely
            # caps physical cards, so an amount-2 Double Turbo payment may
            # finish after selecting one card.
            "numberToSelect": amount,
            "minimumToSelect": -1,
            "valueToSelect": amount,
            "forced": True,
        }
        picked = await self._run_pick_offer(
            player_id, source_entity_id, node,
            SelectionKind.RETREAT_COST_ENTITY_LIST.value,
            valid, amount, 1, True,
        )
        await self._dismiss_pulled_out_picker_card(player_id)
        if enough(picked):
            return picked
        logging.warning(
            f"[Session {self.game_id}] Energy payment {amount} underpaid by "
            f"{picked}; applying a legal automatic payment."
        )
        return automatic_payment()

    async def prompt_damage_counter_placement(
        self,
        player_id: str,
        source_entity_id: str,
        candidates: List[Any],
        count: int,
        amount_per_click: int = 10,
        prompt: str = "Place damage counters",
        minimum: Optional[int] = None,
    ) -> Dict[str, int]:
        """Native click-to-place picker (MultiSelectEntityListTargetInformation,
        command Q.N): the player clicks a valid target repeatedly, each click
        stamping a live +amount_per_click damage bubble; Done gates on
        `count` total clicks, or on `minimum` when given ("move up to 2":
        Damage Pump lets the player stop after 1).

        Returns entity_id -> counters placed (zero-click targets omitted).
        """
        player = self.players[player_id]
        valid = [c.entity_id for c in candidates]
        if not valid or count <= 0:
            return {}
        if isinstance(player, AIPlayer):
            return await player.brain.place_counters(
                self, player_id, source_entity_id, candidates, count, minimum,
                default={valid[0]: count})
        needed = count if minimum is None else max(0, min(minimum, count))

        node = {
            "name": SelectionKind.MULTI_SELECT_ENTITY_LIST.value,
            "selected": True,
            "targetPrompt": {"id": prompt},
            "validTargets": valid,
            "numberToSelect": count,
            "minimumToSelect": needed,
            "forced": needed > 0,
            "amountPerClick": amount_per_click,
            # Q.m.HintStrength only feeds CheckHintStrength's b.w reveal-composite
            # branch (this node isn't b.w), so an empty map still renders the
            # normal strong glow; must be non-null (unguarded foreach).
            "hintTargetMap": {},
        }
        await self._set_opponents_waiting(player_id, True)
        try:
            for _ in range(MAX_SELECTION_RETRIES):
                counter = self._next_selection_counter(player_id)
                offer = {
                    "gameID": self.game_id,
                    "counter": counter,
                    "prompt": None,
                    "offerLength": 60000,
                    "startingTimestamp": int(time.time() * 1000),
                    "forced": needed > 0,
                    "targetType": SelectionKind.MULTI_SELECT_ENTITY_LIST.value,
                    "ignoreFirst": True,
                    "selectionParams": {},
                    "optimalPlayMap": [],
                    "sourceID": source_entity_id,
                    "targetMap": {source_entity_id: [node]},
                }
                reply = await self.prompt_selection_message(
                    player,
                    OutboundMsg.SELECTION_WITH_TARGETS_REQUIRED.value,
                    offer,
                    expected_counter=counter,
                )
                selection = reply.get("selection") if isinstance(reply, dict) else None
                if not isinstance(selection, dict):
                    if needed <= 0:
                        return {}
                    logging.warning(
                        f"[Session {self.game_id}] Damage counter placement got no "
                        f"selection; re-offering."
                    )
                    continue
                tally: Dict[str, int] = {}
                total = 0
                for response in selection.get("targetResponses") or []:
                    if not isinstance(response, dict):
                        continue
                    for entry in response.get("entities") or []:
                        if not isinstance(entry, dict) or total >= count:
                            continue
                        target = entry.get("target")
                        clicks = entry.get("selections") or 0
                        if target not in valid or clicks <= 0:
                            continue
                        clicks = min(clicks, count - total)
                        tally[target] = tally.get(target, 0) + clicks
                        total += clicks
                if total <= 0 < needed:
                    logging.warning(
                        f"[Session {self.game_id}] Damage counter placement placed "
                        f"nothing of {needed}; re-offering."
                    )
                    continue
                if total < needed:
                    logging.warning(
                        f"[Session {self.game_id}] Damage counter placement totaled "
                        f"{total}/{needed}; applying as sent."
                    )
                return tally
            return {valid[0]: needed} if needed > 0 else {}
        finally:
            await self._set_opponents_waiting(player_id, False)

    async def _run_pick_offer(
        self,
        player_id: str,
        source_entity_id: str,
        node: Dict[str, Any],
        target_type: str,
        valid: List[str],
        count: int,
        min_effective: int,
        forced: bool,
    ) -> List[str]:
        """Sends a single-node SelectionWithTargetsRequired pick offer and
        collects the replied entityList; opponents see a waiting banner."""
        player = self.players[player_id]
        await self._set_opponents_waiting(player_id, True)
        try:
            for _ in range(MAX_SELECTION_RETRIES):
                counter = self._next_selection_counter(player_id)
                offer = {
                    "gameID": self.game_id,
                    "counter": counter,
                    "prompt": None,
                    "offerLength": 60000,
                    "startingTimestamp": int(time.time() * 1000),
                    "forced": forced,
                    "targetType": target_type,
                    # ignoreFirst auto-selects the lone map key and dives
                    # straight into the target node.
                    "ignoreFirst": True,
                    "selectionParams": {},
                    "optimalPlayMap": [],
                    "sourceID": source_entity_id,
                    "targetMap": {source_entity_id: [node]},
                }
                reply = await self.prompt_selection_message(
                    player,
                    OutboundMsg.SELECTION_WITH_TARGETS_REQUIRED.value,
                    offer,
                    expected_counter=counter,
                )
                selection = reply.get("selection")
                if selection is None:
                    if min_effective == 0:
                        return []
                    continue
                picked: List[str] = []
                responses = selection.get("targetResponses") or [] \
                    if isinstance(selection, dict) else []
                for response in responses:
                    if isinstance(response, dict):
                        picked.extend(
                            t for t in (response.get("entityList") or []) if t in valid
                        )
                picked = picked[:count]
                if len(picked) >= min_effective:
                    return picked
                logging.warning(
                    f"[Session {self.game_id}] Card pick under-picked "
                    f"({len(picked)}/{min_effective}); re-offering."
                )
            return valid[:min_effective]
        finally:
            await self._set_opponents_waiting(player_id, False)

    async def _set_opponents_waiting(self, player_id: str, waiting: bool):
        """Shows/clears the "opponent is deciding" banner on the other clients."""
        for pid, viewer in self.players.items():
            if pid == player_id:
                continue
            if waiting:
                await self._send_pause_prompt(viewer, PROMPT_WAIT_OPPONENT_DECISION)
            else:
                await self._send_close_pause_prompt(viewer)

    async def _flush_effect_runs(self, ctx: EffectContext,
                                 default: str = GameSequence.GROUPED_MOVE.value):
        """Sends an effect's queued messages as per-viewer bracket runs."""
        for pid, viewer in self.players.items():
            for name, msgs in ctx.bracket_runs_for(pid, default):
                if msgs:
                    await self.send_game_sequence([viewer], name, msgs)

    # ------------------------------------------------------------------
    # Knockouts, prizes, promotion, game end
    # ------------------------------------------------------------------

    async def resolve_knockouts(self, ctx: EffectContext, _ko_depth: int = 0):
        """Discards each knocked-out stack, awards prizes, promotes a new
        Active for the losing side, and checks every win condition."""
        if not ctx.knockouts:
            return
        # Snapshot ON_KNOCKED_OUT triggers BEFORE any stack moves: ability_locked
        # reads board position, so the carrier must still be top-level in-play;
        # was_active is captured here too (Radiant Jirachi's Active-spot gate).
        ko_triggers: List[Tuple[PokemonEntity, str, Ability, bool]] = []
        # The Energy each KO'd Pokemon had attached (Shining Ho-Oh's Golden
        # Wing moves some of it from the discard pile afterwards).
        ko_energies = {p.entity_id: list(self.board_state.attached_energies(p))
                       for p in ctx.knockouts}
        for pokemon in ctx.knockouts:
            owner_id = pokemon.owning_player_id
            if owner_id is None:
                continue
            was_active = self.board_state.active_pokemon(owner_id) is pokemon
            for ability in live_abilities(
                    self.board_state, pokemon,
                    printed_locked=ability_locked(self.board_state, pokemon)):
                if ability.has_trigger(Triggers.ON_KNOCKED_OUT):
                    ko_triggers.append((pokemon, owner_id, ability, was_active))

        # Special-energy leave-play hooks (Gift Energy's draw) snapshotted with
        # the KO'd carrier before any stack moves; run only for attack KOs.
        # "By DAMAGE from an attack" needs a real hit in ctx.attack_damage --
        # ctx.knock_out() direct KOs and as_counters placement never qualify.
        def _damage_ko(pokemon) -> bool:
            return ctx.is_attack_effect() \
                and pokemon.entity_id in ctx.attack_damage
        energy_ko_hooks: List[Tuple[str, Any, Any]] = []
        for pokemon in ctx.knockouts:
            owner_id = pokemon.owning_player_id
            if owner_id is None or not _damage_ko(pokemon) \
                    or ctx.attacker.owning_player_id == owner_id:
                continue
            for energy in self.board_state.attached_energies(pokemon):
                definition = def_for(energy.archetype_id)
                hook = getattr(definition, "on_carrier_knocked_out", None)
                # A Special Energy whose effects are switched off at the
                # knockout (Temple of Sinnoh in play) gives nothing; one an
                # attack discarded first (Calamity Storm) no longer stops it.
                if (hook is not None and hook is not unimplemented
                        and not special_energy_suppressed(self.board_state, energy)):
                    energy_ko_hooks.append((owner_id, hook, energy))

        # Leap Through Time (Celebi): "flip a coin. If heads, shuffle this
        # Pokemon and all cards attached to it into your deck, and your
        # opponent can't take any Prize cards for it" -- decided before the
        # Prizes are counted.
        no_prize_kos = set()
        for pokemon in list(ctx.knockouts):
            owner_id = pokemon.owning_player_id
            if owner_id is None:
                continue
            for ability in live_abilities(
                    self.board_state, pokemon,
                    printed_locked=ability_locked(self.board_state, pokemon)):
                if ability.effect is None \
                        or not ability.has_trigger(Triggers.ON_KNOCKED_OUT_REPLACEMENT):
                    continue
                rep_ctx = EffectContext(self, owner_id, pokemon, ability)
                rep_ctx.ko_pokemon = pokemon
                saved = await ability.effect(rep_ctx)
                await self._flush_effect_runs(rep_ctx)
                if saved:
                    no_prize_kos.add(pokemon.entity_id)
                    if not hasattr(ctx, "knockout_destinations"):
                        ctx.knockout_destinations = {}
                    ctx.knockout_destinations[pokemon.entity_id] = ("deck", True)
                break

        # Prize counts/destinations evaluate BEFORE any stack moves so the
        # KO'd Pokemon's own passives and Special Conditions still count.
        passive_pairs = active_passives(self.board_state)
        prize_plans: List[Tuple[str, int, str]] = []
        ally_triggers: List[Tuple[PokemonEntity, str, Ability, PokemonEntity, bool]] = []
        self_triggers: List[Tuple[PokemonEntity, str, Ability, bool, bool]] = []
        # ON_OPPONENT_KNOCKED_OUT (Hypno Hypnotic Pendulum): the KO'd
        # Pokemon was its owner's Active; fires after the stack leaves play
        # and before promotion.
        opp_ko_triggers: List[Tuple[PokemonEntity, str, Ability, PokemonEntity]] = []
        for pokemon in ctx.knockouts:
            owner_id = pokemon.owning_player_id
            if owner_id is None:
                continue
            count = prize_value(pokemon.archetype_id)
            for passive, carrier in passive_pairs:
                count = passive.modify_prizes_for_knockout(pokemon, ctx, count, carrier)
            extra_seen = set()
            for passive, carrier in passive_pairs:
                key = getattr(passive, "stacking_key", None)
                seen_key = (key, carrier.owning_player_id) if key is not None else None
                if seen_key is not None and seen_key in extra_seen:
                    continue
                extra = await passive.extra_prizes_for_knockout(
                    pokemon, ctx, count, carrier)
                if seen_key is not None:
                    extra_seen.add(seen_key)
                count += extra
            # This-turn bonus-prize watchers (Star Order): attack-damage KOs
            # only, evaluated pre-move so Active-spot predicates still hold.
            taker_id = self._opponent_id(owner_id)
            if _damage_ko(pokemon) and ctx.attacker.owning_player_id == taker_id:
                for watcher in self.turn_state.extra_prize_watchers:
                    if watcher["player_id"] != taker_id:
                        continue
                    attacker_ok = watcher.get("attacker_predicate")
                    target_ok = watcher.get("target_predicate")
                    if attacker_ok is not None and not attacker_ok(ctx.attacker):
                        continue
                    if target_ok is not None and not target_ok(pokemon):
                        continue
                    count += watcher.get("prizes", 1)
            mode = next(
                (m for passive, carrier in passive_pairs
                 for m in [passive.prize_destination(pokemon, ctx, carrier)] if m),
                "hand",
            )
            if pokemon.entity_id in no_prize_kos:
                count = 0
            prize_plans.append((taker_id, max(0, count), mode))
            ko_from_attack = _damage_ko(pokemon) \
                and ctx.attacker.owning_player_id != owner_id
            # The KO'd Pokemon's own pre-discard triggers (the Batons ride
            # it as Tools, so a lock on its Abilities does not reach them).
            own_locked = ability_locked(self.board_state, pokemon)
            was_active = self.board_state.active_pokemon(owner_id) is pokemon
            for ability in live_abilities(self.board_state, pokemon,
                                          printed_locked=own_locked):
                if not ability.has_trigger(Triggers.ON_KNOCKED_OUT_IN_PLAY):
                    continue
                self_triggers.append(
                    (pokemon, owner_id, ability, ko_from_attack, was_active))
            for ally in self.board_state.pokemon_in_play(owner_id):
                if ally is pokemon or ally in ctx.knockouts:
                    continue
                for ability in live_abilities(
                        self.board_state, ally,
                        printed_locked=ability_locked(self.board_state, ally)):
                    if not ability.has_trigger(Triggers.ON_ALLY_KNOCKED_OUT):
                        continue
                    ally_triggers.append(
                        (ally, owner_id, ability, pokemon, ko_from_attack))
            if was_active:
                opp_id = self._opponent_id(owner_id)
                for watcher in self.board_state.pokemon_in_play(opp_id):
                    if watcher in ctx.knockouts:
                        continue
                    for ability in live_abilities(
                            self.board_state, watcher,
                            printed_locked=ability_locked(self.board_state, watcher)):
                        if not ability.has_trigger(Triggers.ON_OPPONENT_KNOCKED_OUT):
                            continue
                        opp_ko_triggers.append((watcher, opp_id, ability, pokemon))
        # ON_KNOCKED_OUT_IN_PLAY / ON_ALLY_KNOCKED_OUT fire pre-discard: the
        # KO'd stack is still on board with its energies attached (the
        # Batons and Exp. Share move Energy off it).
        # Several "when Knocked Out" effects at once: with ONE Pokemon Knocked
        # Out its owner orders them; with two or more, the turn player does
        # (official Q&A: Exp. Share / Amulet of Hope / Surprise Pumpkin).
        # Only effects that actually go off are offered; the ones that don't
        # are no-ops anyway.
        order_chooser = (self.turn_state.active_player_id
                         if len(ctx.knockouts) > 1
                         else ctx.knockouts[0].owning_player_id)
        order_shown = ctx.knockouts[0]
        pre_entries = []
        for victim, owner_id, ability, from_attack, was_active in self_triggers:
            def _self_setup(c, _victim=victim, _from_attack=from_attack,
                            _was_active=was_active):
                c.ko_pokemon = _victim
                c.ko_from_attack = _from_attack
                c.ko_attacker = ctx.attacker if _from_attack else None
                c.was_active_at_ko = _was_active
            pre_entries.append(self._ko_entry(
                owner_id, victim, ability, _self_setup, from_attack, _ko_depth))
        for ally, owner_id, ability, victim, from_attack in ally_triggers:
            def _ally_setup(c, _victim=victim, _from_attack=from_attack):
                c.ko_pokemon = _victim
                c.ko_from_attack = _from_attack
                c.ko_attacker = ctx.attacker if _from_attack else None
            pre_entries.append(self._ko_entry(
                owner_id, ally, ability, _ally_setup, from_attack, _ko_depth))

        # Special-Energy leave-play hooks (Gift Energy's draw) run BEFORE the
        # stack moves: with Splash Energy on the same Pokemon the owner
        # draws up to 7 first and the Pokemon then comes back to hand as an
        # 8th card, not the other way round.
        for owner_id, hook, energy in energy_ko_hooks:
            async def _run_hook(_owner=owner_id, _hook=hook):
                hook_ctx = EffectContext(self, _owner, ctx.attacker, None)
                await _hook(hook_ctx)
                if hook_ctx._messages:
                    await self._flush_effect_runs(hook_ctx)
            pre_entries.append({
                "title": getattr(def_for(energy.archetype_id), "display_name", "") or "Energy",
                "applies": lambda: True, "run": _run_hook})
        await self._run_ko_effects_in_order(pre_entries, order_chooser,
                                            order_shown)

        promotions: List[str] = []
        for pokemon in ctx.knockouts:
            owner_id = pokemon.owning_player_id
            if owner_id is None:
                continue
            taker_id = self._opponent_id(owner_id)
            discard = self.board_state.find_player_area(owner_id, "discard")
            if not discard:
                continue
            was_active = self.board_state.active_pokemon(owner_id) is pokemon
            # "Knocked Out by damage from an opponent's attack": stamped on
            # the entity so a destination passive (Splash Energy's "put that
            # Pokemon into your hand") can read the cause without a ctx.
            pokemon.ko_by_opposing_attack_damage = bool(
                _damage_ko(pokemon)
                and ctx.attacker is not None
                and ctx.attacker.owning_player_id != owner_id)
            pokemon.ko_attacker = ctx.attacker if pokemon.ko_by_opposing_attack_damage else None
            # Lost City-style passives (Lost Zone) redirect the KO'd Pokemon
            # stack; energy/tools always fall to the discard pile -- unless
            # the effect that Knocked it Out routes the whole stack itself
            # (Lost Crisis: "that Pokemon and all cards attached to it").
            override = getattr(ctx, "knockout_destinations", {}).get(pokemon.entity_id)
            whole_stack = bool(override and override[1])
            if override:
                dest_name = override[0]
            else:
                # Every redirect that applies (Splash Energy's hand, Lost
                # City's Lost Zone): with more than one, the Knocked Out
                # Pokemon's owner chooses which replaces the discard pile.
                options = []
                whole = set()
                for p, c in active_passives(self.board_state):
                    d = p.knockout_destination(pokemon, c)
                    if d and p.knockout_whole_stack(pokemon, c):
                        whole.add(d)
                    if d and d not in [o[0] for o in options]:
                        label = getattr(def_for(getattr(c, "archetype_id", None)), "display_name", None) or d
                        options.append((d, label))
                dest_name = options[0][0] if options else "discard"
                if len(options) > 1:
                    ask = EffectContext(self, owner_id, None, None)
                    index = await ask.present_card_choice(
                        pokemon, "Where does the Knocked Out Pokémon go?",
                        [label for _, label in options], player_id=owner_id)
                    if isinstance(index, int) and 0 <= index < len(options):
                        dest_name = options[index][0]
                whole_stack = dest_name in whole
            dest_area = self.board_state.find_player_area(owner_id, dest_name) or discard
            stack = [pokemon] + _stack_descendants(pokemon)
            # Every destination is decided while the stack is still in play:
            # a card that names its own (U-Turn Board's "into your hand")
            # speaks through a passive, and the first move would silence it.
            destinations = {}
            for entity in stack:
                # A Pokemon card riding as an Energy or Tool is an attached
                # card: it goes where the attachments go.
                area = dest_area if (whole_stack or is_stacked_pokemon(entity)) else discard
                # A card the other player put there (Team Flare Hyper Gear)
                # goes to its owner's discard pile.
                foreign = getattr(entity, "home_player_id", None)
                if foreign and foreign != owner_id and not is_stacked_pokemon(entity):
                    entity.home_player_id = None
                    destinations[entity.entity_id] =                         self.board_state.find_player_area(foreign, "discard") or discard
                    continue
                # Prism Star: anything in the stack that would hit a discard
                # pile goes to the Lost Zone instead, the Pokemon included.
                if area is discard or dest_name == "discard":
                    if discard_area_name(entity.archetype_id) == "lostZone":
                        area = self.board_state.find_player_area(
                            owner_id, "lostZone") or area
                if area is discard:
                    own = discard_destination_for(self.board_state, entity)
                    if own:
                        area = self.board_state.find_player_area(
                            owner_id, own) or area
                destinations[entity.entity_id] = area
            moves = []
            if isinstance(pokemon, CompositePokemonEntity):
                # The halves go where the Pokemon would; every other member
                # keeps the destination decided above.
                moves, _ = legends.depart_legend(
                    self, pokemon, destinations[pokemon.entity_id],
                    destinations=destinations)
                stack = [m for m in stack if m is not pokemon]
            else:
                for entity in stack:
                    area = destinations[entity.entity_id]
                    position = len(area.children)
                    if self.board_state.move_card(entity.entity_id, area.entity_id):
                        moves.append(self._entity_moved_msg(
                            entity.entity_id, area.entity_id, position
                        ))
            if dest_name == "deck":
                # Shuffled in, not placed on top (Leap Through Time).
                random.shuffle(dest_area.children)
            # Every Pokemon in the stack (the KO'd top plus any tucked
            # pre-evolutions) sheds Special Conditions, attack locks, and any
            # turn-scoped stat-modifier PiPs (Power Tablet) -- it has left play.
            viz_msgs = []
            for member in stack:
                if isinstance(member, PokemonEntity):
                    self.clear_pokemon_effects(member)
                    self.reset_ability_usage(member)
                viz_msg = self._clear_entity_visualizations_msg(member)
                if viz_msg is not None:
                    viz_msgs.append(viz_msg)
            # Restore HP to the printed max so the discarded cards carry no
            # damage counters (the client keeps rendering attr 200490 there);
            # tucked pre-evolutions may hold a stale pre-evolve HP the client
            # still renders, so every stack Pokemon resets, not just the top.
            hp_resets = []
            for member in stack:
                if not isinstance(member, PokemonEntity):
                    continue
                printed_max = member.attribute_originals.get(
                    AttrID.HP.value, member.get_attribute(AttrID.HP, 0)
                )
                member.set_attribute(AttrID.HP, printed_max)
                self._effective_max_seen.pop(member.entity_id, None)
                hp_resets.append(self._build_msg(
                    OutboundMsg.ATTRIBUTE_MODIFIED.value,
                    {
                        "gameID": self.game_id,
                        "entityID": member.entity_id,
                        "attribute": {
                            "name": AttrID.HP.value,
                            "value": printed_max,
                            "originalValue": printed_max,
                            "modValue": None,
                        },
                    },
                ))
            if moves:
                # The attrs ride the Knockout bracket (N.k runs non-move
                # commands generically); a move-less bracket would NRE it.
                moves.extend(hp_resets)
                moves.extend(viz_msgs)
                await self.send_game_sequence(
                    list(self.players.values()), GameSequence.KNOCKOUT, moves
                )
            entry = {
                "archetype_id": pokemon.archetype_id,
                "subtypes": list(subtypes_for(pokemon.archetype_id)),
                # Pokemon Checkup sits between the turns, so a knockout there
                # belongs to neither player's turn: text gated on "Knocked Out
                # during your opponent's last turn" skips these.
                "at_checkup": bool(getattr(self, "_in_pokemon_checkup", False)),
            }
            # "Knocked Out during your opponent's last turn" (Fezandipiti ex,
            # Oricorio-GX) counts every knockout: poison at Checkup, damage
            # counters, a Trainer. kos_by_attack stays narrow because some
            # text does say "by damage from an opponent's attack" (Dhelmise V).
            self.turn_state.kos_suffered.setdefault(owner_id, []).append(dict(entry))
            if _damage_ko(pokemon) and ctx.attacker.owning_player_id != owner_id:
                self.turn_state.kos_by_attack.setdefault(owner_id, []).append(entry)
            if was_active and owner_id not in promotions:
                promotions.append(owner_id)
            logging.info(
                f"[Session {self.game_id}] {pokemon.entity_id} "
                f"({self.players[owner_id].screen_name}) was knocked out."
            )
        prize_awards: Dict[Tuple[str, str], int] = {}
        for taker_id, count, mode in prize_plans:
            if count > 0:
                prize_awards[(taker_id, mode)] = (
                    prize_awards.get((taker_id, mode), 0) + count
                )
        if ctx.extra_prizes and any(t == ctx.player_id for t, _, _ in prize_plans):
            prize_awards[(ctx.player_id, "hand")] = (
                prize_awards.get((ctx.player_id, "hand"), 0) + ctx.extra_prizes
            )
        ctx.knockouts.clear()

        # Fire ON_KNOCKED_OUT triggers after the Knockout brackets/HP resets,
        # before prize taking; ko_from_attack/ko_attacker mirror compute_damage's
        # is_attack/ownership checks.
        trigger_ctxs: List[EffectContext] = []
        if ko_triggers:
            if _ko_depth >= _MAX_KO_TRIGGER_DEPTH:
                logging.error(
                    f"[Session {self.game_id}] ON_KNOCKED_OUT trigger recursion "
                    f"depth exceeded ({_ko_depth}); skipping further triggers."
                )
            else:
                post_entries = []
                for pokemon, owner_id, ability, was_active in ko_triggers:
                    ko_from_attack = _damage_ko(pokemon) \
                        and ctx.attacker.owning_player_id != owner_id
                    ko_attacker = ctx.attacker if ko_from_attack else None

                    def _setup(c, _from_attack=ko_from_attack, _attacker=ko_attacker,
                               _was_active=was_active, _victim=pokemon):
                        c.ko_from_attack = _from_attack
                        c.ko_attacker = _attacker
                        c.was_active_at_ko = _was_active
                        c.ko_pokemon = _victim
                        c.ko_energies = ko_energies.get(_victim.entity_id, [])

                    post_entries.append(self._ko_entry(
                        owner_id, pokemon, ability, _setup, ko_from_attack,
                        _ko_depth, collect=trigger_ctxs))
                await self._run_ko_effects_in_order(post_entries, order_chooser,
                                                    order_shown)

        for watcher, watcher_id, ability, victim in opp_ko_triggers:
            from_attack = _damage_ko(victim) and ctx.attacker is not None \
                and ctx.attacker.owning_player_id != victim.owning_player_id

            def _opp_setup(c, _victim=victim, _from_attack=from_attack):
                c.ko_pokemon = _victim
                c.was_active_at_ko = True
                c.ko_from_attack = _from_attack
                c.ko_attacker = ctx.attacker if _from_attack else None
            await resolve_triggered_ability(
                self, watcher_id, watcher, ability, ctx_setup=_opp_setup,
                _ko_depth=_ko_depth + 1,
            )

        # A player left with no Pokemon in play has lost the game right
        # here; the Prize fan and flight for that Knock Out are skipped and
        # the game ends on "no Pokemon left" (the KO triggers above have
        # already had their chance to bench something).
        wiped_out = [
            owner_id for owner_id in promotions
            if not self.board_state.pokemon_in_play(owner_id)
        ]
        if len(wiped_out) == 1:
            loser = wiped_out[0]
            await self.end_game(
                self._opponent_id(loser),
                f"{self.players[loser].screen_name} has no Pok\u00e9mon left",
            )
            return
        for (taker_id, mode), count in prize_awards.items():
            await self._take_prizes(taker_id, count, destination=mode)
        for taker_id in {t for t, _ in prize_awards}:
            prizes = self.board_state.find_player_area(taker_id, "prizePile")
            if prizes is not None and self.board_state.prizes_dealt.get(taker_id) \
                    and not prizes.children:
                await self.end_game(taker_id, "Took all Prize cards")
        for owner_id in self._promotion_order(promotions):
            if not await self._promote_new_active(owner_id):
                await self.end_game(
                    self._opponent_id(owner_id),
                    f"{self.players[owner_id].screen_name} has no Pokémon left",
                )

        # Trigger effects may cause NEW knockouts of their own;
        # _send_ability_brackets already resolved these inline above, so this
        # is a re-entrant, empty-safe pass (belt-and-suspenders).
        for trigger_ctx in trigger_ctxs:
            if trigger_ctx.knockouts:
                await self.resolve_knockouts(trigger_ctx, _ko_depth=_ko_depth + 1)

    def _ko_entry(self, owner_id: str, card, ability, setup, from_attack: bool,
                  ko_depth: int, collect: Optional[List[EffectContext]] = None):
        """One "when Knocked Out" effect for _run_ko_effects_in_order. It
        goes off per the Ability's trigger_applies when it declares one
        (every such card in the pool does); one that doesn't is always run,
        as before, and checks its own text."""
        def _applies() -> bool:
            # Ability locks were settled when the triggers were collected.
            test = getattr(ability, "trigger_applies", None)
            if test is None:
                return True
            probe = EffectContext(self, owner_id, card, ability)
            setup(probe)
            return bool(test(probe))

        async def _run():
            trigger_ctx = await resolve_triggered_ability(
                self, owner_id, card, ability, ctx_setup=setup,
                _ko_depth=ko_depth + 1)
            if collect is not None and trigger_ctx is not None:
                collect.append(trigger_ctx)
        return {"title": ability.title, "applies": _applies, "run": _run}

    async def _run_ko_effects_in_order(self, entries, chooser_id: Optional[str],
                                       shown_card) -> None:
        """Runs the effects that go off, `chooser_id` picking the next one
        whenever two or more are left; each is re-checked after the one
        before it resolves."""
        remaining = list(entries)
        while remaining:
            live = [e for e in remaining if e["applies"]()]
            if not live:
                return
            index = 0
            if len(live) > 1 and chooser_id is not None:
                ask = EffectContext(self, chooser_id, None, None)
                index = await ask.present_card_choice(
                    shown_card, "Choose which effect to resolve first",
                    [e["title"] for e in live], player_id=chooser_id)
                if not isinstance(index, int) or not 0 <= index < len(live):
                    index = 0
            chosen = live[index]
            remaining.remove(chosen)
            await chosen["run"]()

    async def _settle_effect_knockouts(self, ctx: EffectContext):
        """The knockout check after a Trainer's effect. A Bench the effect
        shrank (Area Zero Underdepths discarded by Megaton Blower) is
        discarded down to size first; then every Pokemon still in play at
        0 HP is Knocked Out together -- one discarded from the Bench is
        not (official Q&A: Terapagos ex that lost Bravery Charm)."""
        await self.enforce_bench_capacity(resolve_lethal=False)
        for player_id in self._turn_order():
            for pokemon in self.board_state.pokemon_in_play(player_id):
                if pokemon.get_attribute(AttrID.HP, 1) <= 0 and pokemon not in ctx.knockouts:
                    ctx.knockouts.append(pokemon)
        ctx.knockouts = [p for p in ctx.knockouts
                         if p.owning_player_id is not None
                         and p in self.board_state.pokemon_in_play(p.owning_player_id)]
        await self.resolve_knockouts(ctx)

    async def _enforce_tool_capacity(self):
        """A Pokemon holding more Pokemon Tools than it may now (Toolbox or
        Rubbish Collecting stopped working): its owner discards Tools until
        only as many as it may hold remain."""
        for player_id in self._turn_order():
            for pokemon in list(self.board_state.pokemon_in_play(player_id)):
                excess = -tool_slots_free(self.board_state, pokemon)
                if excess <= 0:
                    continue
                tools = [c for c in pokemon.children
                         if c.get_attribute(AttrID.TRAINER_TYPE) == TrainerType.POKEMON_TOOL.value]
                ctx = EffectContext(self, player_id, pokemon, None)
                picks = await ctx.choose_cards(
                    tools, excess, minimum=excess,
                    prompt=f"Choose {excess} Pokémon Tool(s) to discard", player_id=player_id)
                picks = list(picks or [])[:excess]
                for tool in tools:
                    if len(picks) >= excess:
                        break
                    if tool not in picks:
                        picks.append(tool)
                await ctx.discard_cards(picks)
                await self._flush_effect_runs(ctx)

    async def enforce_bench_capacity(self, resolve_lethal: bool = True):
        """Bench-shrink ruling (Collapsed Stadium): every over-capacity player
        picks their excess Benched Pokemon and discards the stacks -- NOT a
        Knock Out (no prizes, no ON_KNOCKED_OUT). Loops until stable since a
        discard can itself toggle capacity passives.

        resolve_lethal=False leaves a Pokemon the settle brought to 0 HP for
        the caller's own knockout check (_settle_effect_knockouts)."""
        if self._enforcing_bench:
            return
        self._enforcing_bench = True
        try:
            for _ in range(_MAX_BENCH_ENFORCE_PASSES):
                if not await self._enforce_bench_capacity_once():
                    await self._enforce_tool_capacity()
                    await self.sync_bench_size()
                    await self.resync_effective_max_hp(resolve_lethal=resolve_lethal)
                    return
            logging.error(
                f"[Session {self.game_id}] Bench capacity never stabilized "
                f"after {_MAX_BENCH_ENFORCE_PASSES} passes; giving up."
            )
            await self.sync_bench_size()
            await self.resync_effective_max_hp(resolve_lethal=resolve_lethal)
        finally:
            self._enforcing_bench = False
            # Every path that can change the board settles through here, so it
            # is the one place persistent player status rows need refreshing.
            await self.sync_player_visualizations()

    async def resync_effective_max_hp(self, resolve_lethal: bool = True,
                                      increases_only: bool = False):
        """Re-syncs in-play Pokemon HP against the live effective max: a
        suppression passive flipping with board position (Tool Jammer entering
        or leaving the Active spot) changes a bonus without any stack change,
        so the attach-site delta shifts never see it. Damage taken stays
        constant; a bonus turning off can make existing damage lethal.

        increases_only applies just the rises and leaves the drops for a
        later full pass (a Stadium discarded mid-attack -- see
        EffectContext.discard_stadium)."""
        lethal = []
        for player_id in self.players:
            for pokemon in list(self.board_state.pokemon_in_play(player_id)):
                new_max = effective_max_hp(self.board_state, pokemon)
                old_max = self._effective_max_seen.get(pokemon.entity_id)
                if increases_only and old_max is not None and new_max < old_max:
                    continue
                self._effective_max_seen[pokemon.entity_id] = new_max
                if old_max is None or old_max == new_max:
                    continue
                current = max(
                    0, pokemon.get_attribute(AttrID.HP, 0) + (new_max - old_max)
                )
                pokemon.set_attribute(AttrID.HP, current)
                envelope = self._sequence_envelope(
                    EMPTY_SEQUENCE_ID, self._hp_attribute_msg(pokemon)
                )
                await self.broadcast_packet(
                    OutboundMsg.SEQUENCE_MESSAGE.value, envelope
                )
                if current <= 0:
                    lethal.append(pokemon)
        if not resolve_lethal:
            return lethal
        if lethal:
            # Knocked Out together (a Stadium left play): one set, so a
            # double Active Knock Out promotes in next-turn order.
            pending = getattr(self, "_checkup_knockouts", None)
            if pending is not None:
                for pokemon in lethal:
                    await self._resolve_raw_knockout(pokemon)
            else:
                await self._resolve_raw_knockouts(lethal)
        return lethal

    async def sync_bench_size(self):
        """Plays the bench-resize choreography when a capacity passive
        (Collapsed Stadium entering/leaving, Eternatus VMAX) changed a
        player's bench size since the last broadcast attr 201920 value."""
        viewers = list(self.players.values())
        for player_id in self.players:
            bench = self.board_state.find_player_area(player_id, "bench")
            if bench is None:
                continue
            capacity = effective_bench_capacity(self.board_state, player_id)
            if bench.get_attribute(AttrID.AREA_SLOTS) == capacity:
                continue
            # Compact stamps to 0..n-1 (slot order): a survivor stamped beyond
            # the shrunk width would render off the mat. Same-bench EntityMoveds
            # re-stamp A.m via m.I -- never attr 10920, whose override would
            # outlive the resize and hijack every later stamp.
            moves = []
            benched = sorted(
                (c for c in bench.children if isinstance(c, PokemonEntity)),
                key=self.board_state.bench_slot_of,
            )
            for new_slot, entity in enumerate(benched):
                if self.board_state.bench_slot_of(entity) == new_slot:
                    continue
                self.board_state.move_card(entity.entity_id, bench.entity_id)
                moves.append(self._entity_moved_msg(
                    entity.entity_id, bench.entity_id, new_slot
                ))
            bench.set_attribute(AttrID.AREA_SLOTS, capacity)
            occupied = {self.board_state.bench_slot_of(c) for c in bench.children}
            empty = [s for s in range(capacity) if s not in occupied]
            bench.set_attribute(AttrID.AREA_EMPTY_SLOTS, empty)
            if moves:
                await self.send_game_sequence(
                    viewers, GameSequence.GROUPED_MOVE, moves
                )
            # M.A keys on the 201860 AttributeModified (IL-verified) and plays
            # S.o re-layout flights for every bench child; the new width comes
            # from attr 201920 (U.E.get_Slots -> BenchLayout.layoutSize).
            await self.send_game_sequence(
                viewers, GameSequence.BENCH_SIZE_MODIFIED,
                [self._area_attr_msg(bench, AttrID.AREA_SLOTS, capacity),
                 self._area_attr_msg(bench, AttrID.AREA_EMPTY_SLOTS, empty)],
            )
            logging.info(
                f"[Session {self.game_id}] Bench of "
                f"{self.players[player_id].screen_name} resized to {capacity}."
            )

    def _area_attr_msg(self, area, attr: AttrID, value) -> Dict[str, Any]:
        """AttributeModified for a play-area attribute (bench slots/gaps)."""
        return self._build_msg(
            OutboundMsg.ATTRIBUTE_MODIFIED.value,
            {
                "gameID": self.game_id,
                "entityID": area.entity_id,
                "attribute": {
                    "name": attr.value,
                    "value": value,
                    "originalValue": value,
                    "modValue": None,
                },
            },
        )

    async def _enforce_bench_capacity_once(self) -> bool:
        """One enforcement pass; True iff it discarded.

        Every over-capacity player picks before anything moves, and the
        picks are then discarded together (Collapsed Stadium ruling). The
        owner of a Bench-shrinking Stadium in play picks first -- whoever
        put Collapsed Stadium into play -- then the other player; with no
        such Stadium, the turn player goes first."""
        order = self._turn_order()
        first_id = self._bench_shrink_stadium_owner() or self.turn_state.active_player_id
        if first_id in self.players:
            order = [first_id] + [p for p in order if p != first_id]
        picks: List[Tuple[str, Any, PokemonEntity]] = []
        for player_id in order:
            bench = self.board_state.find_player_area(player_id, "bench")
            if bench is None:
                continue
            overflow = len(bench.children) -                 effective_bench_capacity(self.board_state, player_id)
            if overflow <= 0:
                continue
            candidates = [c for c in bench.children if isinstance(c, PokemonEntity)]
            overflow = min(overflow, len(candidates))
            if overflow <= 0:
                continue
            picked_ids = await self.prompt_entity_picker(
                player_id, candidates[0].entity_id, candidates, overflow,
                prompt=PROMPT_DISCARD_BENCH,
            )
            for entity_id in picked_ids[:overflow]:
                picked = self.board_state.get_entity(entity_id)
                if isinstance(picked, PokemonEntity) and picked.parent is bench:
                    picks.append((player_id, bench, picked))
        discarded = False
        for player_id, bench, picked in picks:
            if picked.parent is bench:
                await self._discard_bench_stack(player_id, picked)
                discarded = True
        return discarded

    def _bench_shrink_stadium_owner(self) -> Optional[str]:
        """The player who put the in-play Stadium that caps Bench size
        (Collapsed Stadium) into play, if there is one."""
        area = self.board_state.find_global_area("activeStadium")
        for stadium in (area.children if area else []):
            passive = getattr(def_for(stadium.archetype_id), "passive", None)
            if passive is None:
                continue
            if any(passive.bench_capacity(pid, stadium) is not None
                   for pid in self.players):
                return stadium.owning_player_id
        return None

    async def _discard_bench_stack(self, player_id: str, pokemon):
        """Discards a benched stack (Pokemon + attachments) for the bench-shrink
        ruling: everything to the owner's discard in one GroupedMove bracket.
        Prism Star cards go to the Lost Zone instead, card by card, as they
        do from every other discard path (discard_area_name)."""
        discard = self.board_state.find_player_area(player_id, "discard")
        if not discard:
            return
        stack = [pokemon] + _stack_descendants(pokemon)
        moves = []
        if isinstance(pokemon, CompositePokemonEntity):
            moves, _ = legends.depart_legend(self, pokemon, discard)
            stack = [m for m in stack if m is not pokemon]
        else:
            for entity in stack:
                pile = self.board_state.find_player_area(
                    player_id, discard_area_name(entity.archetype_id)) or discard
                position = len(pile.children)
                if self.board_state.move_card(entity.entity_id, pile.entity_id):
                    moves.append(self._entity_moved_msg(
                        entity.entity_id, pile.entity_id, position
                    ))
        for member in stack:
            if isinstance(member, PokemonEntity):
                self.clear_pokemon_effects(member)
                self.reset_pokemon_damage(member)
                self.reset_ability_usage(member)
            viz_msg = self._clear_entity_visualizations_msg(member)
            if viz_msg is not None:
                moves.append(viz_msg)
        if not moves:
            return
        # The client keeps rendering attr 200490 on discarded cards -- reset
        # every stack Pokemon (tucked pre-evolutions included), not just the top.
        for member in stack:
            if isinstance(member, PokemonEntity):
                moves.append(self._hp_attribute_msg(member))
        await self.send_game_sequence(
            list(self.players.values()), GameSequence.GROUPED_MOVE, moves
        )
        logging.info(
            f"[Session {self.game_id}] {pokemon.entity_id} "
            f"({self.players[player_id].screen_name}) discarded to the bench "
            f"capacity ruling."
        )

    async def _take_prizes(self, player_id: str, count: int,
                           destination: str = "hand",
                           minimum: Optional[int] = None,
                           opens_window: bool = True) -> List[Any]:
        """The player picks `count` face-down prizes and takes them to hand;
        a non-hand `destination` (Billowing Smoke's discard, Barbaracle's
        lostZone) reroutes the picked prizes there after the reveal.
        minimum<count makes the pick "up to count" (Peonia); returns the
        cards actually taken.

        opens_window=False keeps the ON_TAKEN_AS_PRIZE window shut: it
        belongs to TAKING a Prize card (a Knock Out, "take 1 more Prize
        card"), not to an effect that merely puts Prize cards into your hand
        -- Peonia, like Gladion, gives no Jirachi {*} / Greedy Dice window."""
        prize_area = self.board_state.find_player_area(player_id, "prizePile")
        hand_area = self.board_state.find_player_area(player_id, "hand")
        if not prize_area or not hand_area:
            return []
        count = min(count, len(prize_area.children))
        if count <= 0:
            return []
        player = self.players[player_id]
        prize_ids = [c.entity_id for c in prize_area.children]
        needed = count if minimum is None else min(minimum, count)
        if isinstance(player, AIPlayer) or needed >= len(prize_ids):
            # Nothing to choose: every remaining Prize is coming (the last
            # KO of the game, a 2-prize KO with 2 left), so no fan.
            picked = prize_ids[:count]
        else:
            picked = await self._prompt_prize_pick(player_id, prize_ids, count,
                                                   minimum=minimum)
        cards = [self.board_state.get_entity(i) for i in picked]
        # Prize-take provenance window (Dream Ball, Jirachi {*}, Greedy Dice):
        # both texts read "if you took it as a FACE-DOWN Prize card ... before
        # you put it into your hand". Where the card sits when the question is
        # asked decides which ability lock applies -- in hand Garbotoxin would
        # silence it, among the Prizes nothing does -- so the lock is JUDGED
        # here, while the card is still a Prize, and remembered.
        #
        # The window itself only RUNS after the WithOpenPrizeCards flight
        # below. The client's r.B prize fan (opened by the pick) stays up,
        # blacked out, until that bracket closes it; a dialog or a second
        # prize pick sent while it is up never reaches the player and the game
        # stalls (seen live: Peonia taking Jirachi {*}). A Prize already turned
        # face up (Town Map) was not taken face down, so it opens no window.
        window: List[Any] = []
        if destination == "hand" and opens_window:
            for card in cards:
                if card is None or card.face_up or card.parent is not prize_area:
                    continue
                if not self._has_prize_window(card):
                    continue
                if abilities_disabled(self.board_state, card):
                    continue
                window.append(card)
        intros = []
        moves = []
        for card in cards:
            if card is None or card.parent is not prize_area:
                continue
            position = len(hand_area.children)
            if not self.board_state.move_card(card.entity_id, hand_area.entity_id):
                continue
            intros.append(self._entity_introduced_msg(card))
            moves.append(self._entity_moved_msg(
                card.entity_id, hand_area.entity_id, position
            ))
        if not moves:
            return []
        taken = [c for c in cards
                 if c is not None and c.parent is not prize_area]
        gap_msg = self._refresh_prize_gaps(player_id, prize_area)
        count_taken = len(moves)
        self.turn_state.prizes_taken[player_id] = (
            self.turn_state.prizes_taken.get(player_id, 0) + count_taken
        )
        self.stat_add(player_id, "prizecardstaken", count_taken)
        logging.info(
            f"[Session {self.game_id}] {player.screen_name} takes "
            f"{count_taken} Prize card(s)."
        )
        # Prize faces are the taker's knowledge only; the opponent sees the
        # face-down cards fly to hand.
        for pid, viewer in self.players.items():
            await self.send_game_sequence(
                [viewer],
                GameSequence.WITH_OPEN_PRIZE_CARDS,
                ((intros + moves) if pid == player_id else list(moves)) + [gap_msg],
            )
        # Now the fan is closed and the cards sit in hand on both clients:
        # open the window. Jirachi {*} benches itself from there and takes
        # its extra Prize through a fresh fan; Dream Ball / Greedy Dice play
        # themselves off the hand. The lock was judged above, so the hand
        # lock (Garbotoxin) is not asked again.
        for card in window:
            if card.parent is hand_area:
                await self._fire_triggered_abilities(
                    player_id, card, Triggers.ON_TAKEN_AS_PRIZE,
                    ignore_locks=True)
        if destination != "hand":
            # Reroute the taken prizes: a plain GroupedMove after the reveal
            # flow, with intros to the opponent (public-pile arrival reveals).
            # needs live client verification: non-hand prize-take choreography
            dest_area = self.board_state.find_player_area(player_id, destination)
            if dest_area is None:
                return taken
            reroute_intros, reroute_moves = [], []
            for card in cards:
                if card is None or card.parent is not hand_area:
                    continue
                position = len(dest_area.children)
                if self.board_state.move_card(card.entity_id, dest_area.entity_id):
                    reroute_intros.append(self._entity_introduced_msg(card))
                    reroute_moves.append(self._entity_moved_msg(
                        card.entity_id, dest_area.entity_id, position))
            if reroute_moves:
                opponent = self.players.get(self._opponent_id(player_id))
                if opponent is not None:
                    await self.send_game_sequence(
                        [opponent], GameSequence.SERIAL_SEQUENCE, reroute_intros)
                await self.send_game_sequence(
                    list(self.players.values()), GameSequence.GROUPED_MOVE,
                    reroute_moves)
        return taken

    @staticmethod
    def _has_prize_window(card) -> bool:
        """True when the card carries an ON_TAKEN_AS_PRIZE ability (PIE slot or
        definition -- trainers carry no PIE slot)."""
        for entry in card.get_attribute(AttrID.PIE_ABILITIES) or []:
            if not isinstance(entry, dict):
                continue
            ability = ABILITIES_BY_ID.get(entry.get("abilityID"))
            if ability is not None and ability.has_trigger(Triggers.ON_TAKEN_AS_PRIZE):
                return True
        for ability in getattr(def_for(card.archetype_id), "abilities", None) or []:
            if ability.has_trigger(Triggers.ON_TAKEN_AS_PRIZE):
                return True
        return False

    def _refresh_prize_gaps(self, player_id: str, prize_area) -> Dict[str, Any]:
        """Marks taken prize positions in the pile's AREA_EMPTY_SLOTS so the
        next pick's fan leaves gaps at them (SlotAssociatedAreaRenderRequester
        skips the listed grid slots); returns the AttributeModified message."""
        dealt = self.board_state.prizes_dealt.get(player_id, 0)
        occupied = {
            c.board_slot if c.board_slot is not None else i
            for i, c in enumerate(prize_area.children)
        }
        gaps = [s for s in range(dealt) if s not in occupied]
        prize_area.set_attribute(AttrID.AREA_EMPTY_SLOTS, gaps)
        return self._build_msg(
            OutboundMsg.ATTRIBUTE_MODIFIED.value,
            {
                "gameID": self.game_id,
                "entityID": prize_area.entity_id,
                "attribute": {
                    "name": AttrID.AREA_EMPTY_SLOTS.value,
                    "value": gaps,
                    "originalValue": gaps,
                    "modValue": None,
                },
            },
        )

    async def _prompt_prize_pick(self, player_id: str, prize_ids: List[str],
                                 count: int, prompt: Optional[str] = None,
                                 minimum: Optional[int] = None,
                                 prize_area=None) -> List[str]:
        """Prize-pile pick via the r.B fan-out UI; falls back to the top ones.

        minimum<count offers an "up to count" pick (Peonia); prize_area may be
        the OPPONENT's pile (Shuffle Dance) -- r.B fans whichever pile owns
        the validTargets (SelectingOpponentCards keys off the first one)."""
        player = self.players[player_id]
        if isinstance(player, AIPlayer):
            return prize_ids[:count]
        prompt_id = prompt or PROMPT_TAKE_PRIZE
        if prize_area is None:
            prize_area = self.board_state.find_player_area(player_id, "prizePile")
        needed = count if minimum is None else max(0, min(minimum, count))
        info = {
            "name": SelectionKind.PRIZE_CARD.value,
            "selected": True,
            "targetPrompt": {"id": prompt_id},
            "validTargets": prize_ids,
            "numberToSelect": count,
            "minimumToSelect": needed,
            "forced": needed > 0,
            # r.B gates the ENTIRE pile->slots fly-in on this flag; False
            # SetContents the fan cold (cards teleport into the pick grid).
            "presentPrizesAllowed": True,
            "horizontalLayout": False,
        }
        for _ in range(MAX_SELECTION_RETRIES):
            counter = self._next_selection_counter(player_id)
            offer = {
                "gameID": self.game_id,
                "counter": counter,
                "prompt": {"id": prompt_id},
                "offerLength": 60000,
                "startingTimestamp": int(time.time() * 1000),
                "forced": needed > 0,
                "targetType": SelectionKind.PRIZE_CARD.value,
                "ignoreFirst": True,
                "selectionParams": {},
                "optimalPlayMap": [],
                "sourceID": prize_area.entity_id if prize_area else None,
                "targetMap": {
                    (prize_area.entity_id if prize_area else player_id): [info]
                },
            }
            reply = await self.prompt_selection_message(
                player,
                OutboundMsg.SELECTION_WITH_TARGETS_REQUIRED.value,
                offer,
                expected_counter=counter,
            )
            selection = reply.get("selection")
            if isinstance(selection, dict):
                picked: List[str] = []
                for response in (selection.get("targetResponses") or []):
                    if isinstance(response, dict):
                        picked.extend(
                            t for t in (response.get("entityList") or [])
                            if t in prize_ids
                        )
                if len(picked) >= needed:
                    return picked[:count]
        return prize_ids[:count]

    async def prompt_prize_reveal_pick(
        self, player_id: str, source_id: str,
        prize_ids: List[str], selectable_ids: List[str],
        minimum: int = 0, prompt: Optional[str] = None,
    ) -> Optional[str]:
        """"Look at your Prize cards": reveals every Prize face-up to the picker,
        then offers the standard prize fan restricted to `selectable_ids` (1 of
        them). Returns the picked entityID or None.

        minimum=0 lets the player decline (Hisuian Heavy Ball's "you may");
        minimum=1 forces the pick (Gladion's "put 1 of them into your hand")
        and the fan cannot be dismissed empty.

        The prize node (PrizeCardTargetInformation) satisfies the client's
        IsInPrizeSelectionNode() so the peek-your-prizes click handler stays
        suppressed -- the reveal browser does NOT, which is why it crashed."""
        player = self.players[player_id]
        prize_area = self.board_state.find_player_area(player_id, "prizePile")
        prompt_id = prompt or PROMPT_REVEAL_BASIC_FROM_PRIZE
        if isinstance(player, AIPlayer):
            return selectable_ids[0] if selectable_ids else None
        # Reveal every Prize face-up to the picker only (the fan renders faces
        # off the entity attrs; r.B itself carries no reveal). Caller re-hides.
        intros = [self._entity_introduced_msg(self.board_state.get_entity(pid))
                  for pid in prize_ids if self.board_state.get_entity(pid)]
        if intros:
            await self.send_game_sequence([player], GameSequence.SERIAL_SEQUENCE, intros)
        info = {
            "name": SelectionKind.PRIZE_CARD.value,
            "selected": True,
            "targetPrompt": {"id": prompt_id},
            "validTargets": selectable_ids,
            "numberToSelect": 1,
            "minimumToSelect": minimum,
            "forced": bool(minimum),
            "presentPrizesAllowed": True,
            "horizontalLayout": False,
        }
        for _ in range(MAX_SELECTION_RETRIES):
            counter = self._next_selection_counter(player_id)
            offer = {
                "gameID": self.game_id,
                "counter": counter,
                "prompt": {"id": prompt_id},
                "offerLength": 60000,
                "startingTimestamp": int(time.time() * 1000),
                "forced": bool(minimum),
                "targetType": SelectionKind.PRIZE_CARD.value,
                "ignoreFirst": True,
                "selectionParams": {},
                "optimalPlayMap": [],
                "sourceID": source_id,
                "targetMap": {
                    (prize_area.entity_id if prize_area else player_id): [info]
                },
            }
            reply = await self.prompt_selection_message(
                player,
                OutboundMsg.SELECTION_WITH_TARGETS_REQUIRED.value,
                offer,
                expected_counter=counter,
            )
            selection = reply.get("selection")
            if selection is None:
                return None
            if isinstance(selection, dict):
                for response in (selection.get("targetResponses") or []):
                    if isinstance(response, dict):
                        for t in (response.get("entityList") or []):
                            if t in selectable_ids:
                                return t
                return None
        return None

    async def _promote_new_active(self, player_id: str) -> bool:
        """The player promotes a benched Pokemon into the empty Active spot.
        Returns False when the bench is empty (a loss condition)."""
        board = self.board_state
        bench_area = board.find_player_area(player_id, "bench")
        active_area = board.find_player_area(player_id, "activePokemonArea")
        if not bench_area or not active_area:
            return False
        candidates = [c for c in bench_area.children if isinstance(c, PokemonEntity)]
        if not candidates:
            return False
        # Hypnotic Pendulum: the opponent picks the new Active this time.
        chooser_id = self.turn_state.promotion_chooser.pop(player_id, player_id)
        player = self.players[chooser_id]
        picked = candidates[0]
        if isinstance(player, AIPlayer) and len(candidates) > 1:
            choice = await player.brain.pick_new_active(self, chooser_id, candidates, default=picked)
            picked = choice if choice in candidates else picked
        if not isinstance(player, AIPlayer) and len(candidates) > 1:
            offer = self._placement_offer_value(
                chooser_id, PROMPT_CHOOSE_NEW_ACTIVE, candidates, TARGET_TYPE_ACTIVE
            )
            for _ in range(MAX_SELECTION_RETRIES):
                reply = await self.prompt_selection_message(
                    player,
                    OutboundMsg.SELECTION_WITH_TARGETS_REQUIRED.value,
                    offer,
                    expected_counter=offer["counter"],
                )
                card_id = self._parse_placement_reply(reply, candidates)
                if card_id:
                    picked = self.board_state.get_entity(card_id) or picked
                    break
                offer = self._placement_offer_value(
                    chooser_id, PROMPT_CHOOSE_NEW_ACTIVE, candidates, TARGET_TYPE_ACTIVE
                )
        board.move_card(picked.entity_id, active_area.entity_id)
        self.turn_state.became_active_turn[picked.entity_id] = \
            self.turn_state.turn_number
        logging.info(
            f"[Session {self.game_id}] {player.screen_name} promoted "
            f"{picked.entity_id} to Active."
        )
        # The bare PlayActive executor lets the EntityMoved animate itself.
        await self.send_game_sequence(
            list(self.players.values()),
            GameSequence.PLAY_ACTIVE,
            [self._entity_moved_msg(picked.entity_id, active_area.entity_id, 0)],
        )
        await self.fire_move_to_active_triggers(picked)
        return True

    def stat_add(self, player_id: str, key: str, amount: int = 1):
        """Bumps a player's EOG summary counter (playmat.endgame.stat.<key>)."""
        stats = self.game_stats.setdefault(player_id, {})
        stats[key] = stats.get(key, 0) + amount

    def stat_max(self, player_id: str, key: str, value: int):
        stats = self.game_stats.setdefault(player_id, {})
        if value > stats.get(key, 0):
            stats[key] = value

    def credit_card_damage(self, player_id: str, entity, amount: int):
        """Accumulates damage per attacking card for the EOG MVP pick."""
        guid = getattr(entity, "archetype_id", None)
        if isinstance(entity, CompositePokemonEntity):
            guid = entity.parts[0].archetype_id
        if not guid or amount <= 0:
            return
        name = entity.get_attribute(AttrID.NAME)
        if isinstance(name, dict):
            name = name.get("id", "")
        entry = self.mvp_damage.setdefault(player_id, {}).setdefault(guid, [0, name])
        entry[0] += amount

    def _mvp_for(self, player_id: str) -> Optional[tuple]:
        """(archetype_guid, name_loc_key) of the player's top damage dealer."""
        by_card = self.mvp_damage.get(player_id) or {}
        if not by_card:
            return None
        guid, (_, name) = max(by_card.items(), key=lambda kv: kv[1][0])
        return guid, name

    def _eog_additional_parameters(
        self, viewer_id: str, winner_id: str, reason: str
    ) -> Dict[str, Any]:
        """Per-viewer GameCompletedMessage additionalParameters.

        "GameResult" is REQUIRED: EOGAnimationController_SummaryDialog.Init
        indexes it unguarded and compares against "Win" (KeyNotFoundException
        without it). The me_/opp_ stat keys and GameDuration are optional.
        """
        won = viewer_id == winner_id
        winner_name = self.players[winner_id].screen_name
        params: Dict[str, Any] = {
            "GameResult": {"id": "Win" if won else "Loss"},
            "VictoryReason": {"id": reason},
            "playmat.endgame.stat.gameresult": {
                "id": f"{winner_name} won the match ({reason})."
            },
            # Milliseconds; the summary parses it with double.Parse.
            "GameDuration": {
                "id": str(int((time.time() - self.match_started_at) * 1000))
            },
        }
        for prefix, pid in (("me", viewer_id), ("opp", self._opponent_id(viewer_id))):
            stats = self.game_stats.get(pid, {})
            for key in EOG_STAT_KEYS:
                params[f"{prefix}_playmat.endgame.stat.{key}"] = {
                    "id": str(stats.get(key, 0))
                }
            # Summary-page MVP card render (b.g reads the $...$ key literally).
            mvp = self._mvp_for(pid)
            if mvp:
                guid, name = mvp
                params[f"{prefix}_$playmat.endgame.stat.mvp.archetypeid$"] = {
                    "id": guid
                }
                params[f"{prefix}_playmat.endgame.stat.mvp"] = {"id": name}
        # Summary-page header tiles (EndGameSummaryDamageDealt/CoinRenderer).
        viewer_stats = self.game_stats.get(viewer_id, {})
        params["Damagedealt"] = {"id": str(viewer_stats.get("damagedealt", 0))}
        params["Headsflipped"] = {"id": str(viewer_stats.get("headsflipped", 0))}
        return params

    async def _push_wallet_updates(self):
        """Unsolicited CurrentWallet refresh so earned coins show in the HUD."""
        for player in self.players.values():
            handler = getattr(player, "client_handler", None)
            profile = getattr(handler, "player", None) if handler else None
            if profile is None or getattr(profile, "wallet", None) is None:
                continue
            profile.wallet.refresh_wallet()
            await player.send_packet(
                OutboundMsg.CURRENT_WALLET.value, profile.get_wallet_data()
            )

    def declare_winner(self, winner_id: str, reason: str) -> Dict[str, str]:
        """Pure game-over bookkeeping (no wire/DB): flips the phase and
        records the result; end_game rides it, headless tests call it alone."""
        self.game_result = {
            "winner": winner_id,
            "loser": self._opponent_id(winner_id),
            "reason": reason,
        }
        self.game_phase = GamePhase.GAME_OVER
        # Wake a gameplay task parked at a disconnect boundary so it can unwind.
        self._connection_pause_event.set()
        self._connection_resumed.set()
        return self.game_result

    async def end_game(self, winner_id: str, reason: str):
        """Announces the result on both clients and unwinds the game loop."""
        # From here on no board sequence may reach the clients: the result
        # screen is coming, and the match-end DB writes below await, during
        # which the gameplay task (an AI mid-turn) could otherwise keep
        # sending -- a concede on the Bot's turn froze the client when the
        # Bot's evolution arrived after GameCompleted.
        self._game_ending = True
        loser_id = self._opponent_id(winner_id)
        logging.info(
            f"[Session {self.game_id}] Game over: "
            f"{self.players[winner_id].screen_name} wins ({reason})."
        )
        for pid, player in self._unique_recipients():
            coins = 0 if self.is_solo else (
                COINS_PER_WIN if pid == winner_id else COINS_PER_LOSS
            )
            if isinstance(player, NetworkPlayer):
                # Off the event loop: match-end money/ladder writes can otherwise
                # stall the loop up to the busy timeout under write contention.
                await run_db(
                    _persist_match_result, player.account_id, coins,
                    pid == winner_id, not self.is_solo,
                )
            reward_list = []
            if coins > 0:
                reward_list.append({
                    "name": "GameReward",
                    "rewardType": "Tokens",
                    "rewardAmount": coins,
                    "rewardProductID": EMPTY_SEQUENCE_ID,
                    "rewardCurrency": "Tokens",
                    # rewardDescription must be non-null: the client's
                    # RewardsList getter dereferences its ID unguarded.
                    "rewardDescription": {"id": "playmat.endgame.gamereward"},
                    "rewardReason": "GameCompleted",
                    "selectedFrom": [],
                    "selectedIndex": 0,
                    "rewardSource": "",
                    "index": 0,
                    "openedReward": None,
                })
            envelope = self._sequence_envelope(
                EMPTY_SEQUENCE_ID,
                self._build_msg(
                    OutboundMsg.GAME_COMPLETED_MESSAGE.value,
                    {
                        "gameID": self.game_id,
                        "winner": winner_id,
                        "loser": loser_id,
                        "endOfGameText": {"id": reason},
                        "coins": coins,
                        "exp": 0,
                        "share": False,
                        "rewardList": reward_list,
                        "additionalParameters": self._eog_additional_parameters(
                            pid, winner_id, reason
                        ),
                    },
                ),
            )
            await player.send_packet(OutboundMsg.SEQUENCE_MESSAGE.value, envelope)
        await self._record_tournament_results(winner_id)
        await self._record_legacy_tournament_result(winner_id)
        await self._push_wallet_updates()
        await self._push_account_updates()
        self.declare_winner(winner_id, reason)
        raise GameOver()

    async def _record_legacy_tournament_result(self, winner_id: str):
        """Advances the live Events-scene bracket this game belonged to."""
        ctx = self.pairing.get("legacy_tournament")
        if not ctx:
            return
        try:
            from spirit.game.live_tournament import LiveTournamentManager
            await LiveTournamentManager().record_game_result(
                ctx["active_id"], self.game_id, winner_id)
        except Exception as e:
            logging.error(f"[Session {self.game_id}] Live tournament result "
                          f"recording failed: {e}", exc_info=True)

    async def _record_tournament_results(self, winner_id: str):
        """Applies a tournament game's result to both runs and pushes progress.

        The client learns tournament results out-of-band: the run's
        AsyncTournamentProgressUpdated after every game, and
        AsyncTournamentRewards (with the prize-table grant) when the run
        reaches its win/loss/game cap."""
        ctx = self.pairing.get("tournament")
        if not ctx:
            return
        from spirit.database import tournament_data
        from spirit.game.tournament_manager import TournamentManager, _client_reward
        tournament = TournamentManager().get(ctx.get("tournament_id", ""))
        definition = tournament.definition if tournament else {}
        run_config = (definition or {}).get("run") or {}
        for pid, player in self.players.items():
            if not isinstance(player, NetworkPlayer):
                continue
            entry_id = (ctx.get("entries") or {}).get(pid)
            if not entry_id:
                continue
            opponent_id = self._opponent_id(pid)
            opponent = self.players.get(opponent_id)
            try:
                entry = await run_db(
                    tournament_data.record_game_result, entry_id,
                    pid == winner_id, opponent_id,
                    opponent.screen_name if opponent else "", run_config)
                if not entry:
                    continue
                await player.send_packet(
                    OutboundMsg.ASYNC_TOURNAMENT_PROGRESS_UPDATED.value,
                    {
                        "tournamentID": entry["tournament_id"],
                        "entryID": entry_id,
                        "wins": entry["wins"],
                        "losses": entry["losses"],
                        "rank": 0,
                        "tiebreakers": entry.get("tiebreakers") or 0,
                    },
                )
                if entry.get("run_complete"):
                    finished, granted = await run_db(
                        tournament_data.finish_entry, entry_id, pid,
                        definition, False)
                    if finished:
                        await player.send_packet(
                            OutboundMsg.ASYNC_TOURNAMENT_REWARDS.value,
                            {
                                "entryID": entry_id,
                                "wins": finished["wins"],
                                "losses": finished["losses"],
                                "rewards": [_client_reward(r) for r in granted],
                            },
                        )
            except Exception as e:
                logging.error(
                    f"[Session {self.game_id}] Tournament result recording "
                    f"failed for {pid}: {e}", exc_info=True)

    async def concede(self, account_id: str):
        """Ends the game with the conceding player as loser.

        Runs in the packet-handler task, so end_game's GameOver is swallowed
        here; the gameplay task unwinds by failing its pending selection
        future (or at its next prompt via the GAME_OVER phase guard).
        """
        if self.game_phase == GamePhase.GAME_OVER or account_id not in self.players:
            return
        loser = self.players[account_id]
        try:
            await self.end_game(
                self._opponent_id(account_id),
                f"{loser.screen_name} conceded",
            )
        except GameOver:
            pass
        for player in self.players.values():
            fut = getattr(player, "pending_choice_future", None)
            if fut is not None and not fut.done():
                fut.set_exception(GameOver())

    async def _push_account_updates(self):
        """Unsolicited AccountUpdated so the versus ladder points refresh.

        The client's ReplaceWith swaps ALL account attributes, so the payload
        must carry the full set (build_account_attributes)."""
        pushed = set()
        for player in self.players.values():
            if not isinstance(player, NetworkPlayer) or player.account_id in pushed:
                continue
            pushed.add(player.account_id)
            attributes = await run_db(build_account_attributes, player.account_id)
            await player.send_packet(
                OutboundMsg.ACCOUNT_UPDATED.value,
                {
                    "account": {
                        "username": player.username,
                        "accountID": player.account_id,
                        "attributes": attributes,
                    }
                },
            )

    async def _run_pokemon_checkup(self, active_id: Optional[str] = None):
        """Between-turns checkup, per player (turn order), on that player's
        ACTIVE only: Poison -> Burn -> Sleep -> Paralysis-cure. Then fires
        BETWEEN_TURNS triggered abilities for every in-play Pokemon."""
        active_id = active_id if active_id is not None else self.turn_state.active_player_id
        turn_number = self.turn_state.turn_number
        self._in_pokemon_checkup = True
        self._checkup_knockouts = []
        try:
            await self._run_pokemon_checkup_body(active_id, turn_number)
            await self._flush_checkup_knockouts()
        finally:
            self._in_pokemon_checkup = False
            self._checkup_knockouts = None

    async def _run_pokemon_checkup_body(self, active_id: str, turn_number: int):
        """The checkup itself; _run_pokemon_checkup wraps it in the flag that
        marks its knockouts as happening between the turns."""
        # Scheduled cross-turn effects (Word of Ruin timers) fire FIRST, before
        # conditions; due entries are removed whether their guard passes or not.
        due = [s for s in self.scheduled_effects
               if s["fire_at_checkup_of_turn"] <= turn_number]
        if due:
            due_ids = {id(s) for s in due}
            self.scheduled_effects = [
                s for s in self.scheduled_effects if id(s) not in due_ids
            ]
            for entry in due:
                guard = entry.get("guard")
                if guard is not None and not guard(self.board_state):
                    continue
                await entry["effect"](self)
        poisoned = CLIENT_SPECIAL_CONDITION_NAMES[SpecialConditions.POISONED]
        burned = CLIENT_SPECIAL_CONDITION_NAMES[SpecialConditions.BURNED]
        asleep = CLIENT_SPECIAL_CONDITION_NAMES[SpecialConditions.ASLEEP]
        paralyzed = CLIENT_SPECIAL_CONDITION_NAMES[SpecialConditions.PARALYZED]

        for player_id in self._turn_order():
            active = self.board_state.active_pokemon(player_id)
            if active is None:
                continue

            # Checkup Knock Outs are held (_checkup_knockouts) and resolve
            # together once every Active has been checked; a Knocked Out
            # Active skips its remaining steps.
            conditions = active.get_attribute(AttrID.SPECIAL_CONDITIONS) or []
            if poisoned in conditions:
                await self._checkup_poison(active)
            if active in self._checkup_knockouts:
                continue
            conditions = active.get_attribute(AttrID.SPECIAL_CONDITIONS) or []
            if burned in conditions:
                await self._checkup_burn(player_id, active)
            if active in self._checkup_knockouts:
                continue
            conditions = active.get_attribute(AttrID.SPECIAL_CONDITIONS) or []
            if asleep in conditions:
                await self._checkup_sleep(player_id, active)
            conditions = active.get_attribute(AttrID.SPECIAL_CONDITIONS) or []
            if (
                player_id == active_id
                and paralyzed in conditions
                and self.paralyzed_since.get(active.entity_id, -1) < turn_number
            ):
                await self.send_game_sequence(
                    list(self.players.values()), GameSequence.REMOVE_SPECIAL_CONDITION,
                    # Executor ctor (M.t) indexes the data effects with "Target"
                    [self._entity_id_data_effect_msg("Target", active.entity_id),
                     self._remove_single_condition(active, SpecialConditions.PARALYZED)],
                )

        await self._flush_checkup_knockouts()
        for player_id in self._turn_order():
            for pokemon in list(self.board_state.pokemon_in_play(player_id)):
                await self._fire_triggered_abilities(
                    player_id, pokemon, Triggers.BETWEEN_TURNS
                )
        # Checkup KOs/triggers may have toggled bench-capacity passives.
        await self.enforce_bench_capacity()

    async def _checkup_poison(self, active):
        """Poison tick: 10 * poison_counters (default 1) raw damage."""
        counters = self.poison_counters.get(active.entity_id, 1)
        for passive, carrier in active_passives(self.board_state):
            counters = passive.modify_poison_counters(counters, active, carrier)
        amount = 10 * max(0, counters)
        knocked_out = await self._apply_raw_damage(
            active, amount, GameSequence.POISON_DAMAGE.value
        )
        await self.choreo_pause(1.5)
        if knocked_out:
            await self._resolve_raw_knockout(active)

    async def _checkup_burn(self, player_id: str, active):
        """Burn tick: 2 damage counters (passives may modify), then a flip --
        heads cures; blocks_burn_recovery skips the flip entirely."""
        counters = 2
        for passive, carrier in active_passives(self.board_state):
            counters = passive.modify_burn_counters(counters, active, carrier)
        knocked_out = await self._apply_raw_damage(
            active, max(0, counters) * 10, GameSequence.BURN_DAMAGE.value
        )
        if knocked_out:
            await self.choreo_pause(1.5)
            await self._resolve_raw_knockout(active)
            return
        if burn_recovery_blocked(self.board_state, active):
            return
        flip = random.choice([0, 1])
        heads = flip == 0
        self.stat_add(player_id, "headsflipped", 1 if heads else 0)
        self.stat_add(player_id, "tailsflipped", 0 if heads else 1)
        await self.send_game_sequence(
            list(self.players.values()), GameSequence.FLIP_FOR_BURN,
            [self._build_msg(
                OutboundMsg.MULTIPLE_COIN_FLIP_WITH_CONTEXT_EFFECT.value,
                {
                    "gameID": self.game_id,
                    "resultLst": [flip],
                    "title": {"id": TEXT_BURN_CHECK},
                    "gameText": {"id": TEXT_BURN_CURED if heads else TEXT_STILL_BURNED},
                    "source": active.entity_id,
                    "targets": [active.entity_id],
                },
            )],
        )
        await self.choreo_pause(3.0)
        if heads:
            await self.send_game_sequence(
                list(self.players.values()), GameSequence.REMOVE_SPECIAL_CONDITION,
                [self._entity_id_data_effect_msg("Target", active.entity_id),
                 self._remove_single_condition(active, SpecialConditions.BURNED)],
            )

    async def _checkup_sleep(self, player_id: str, active):
        """Sleep flip: all heads wakes (Thumping Snore's rider flips 2 coins)."""
        # The attack that put it to sleep may ask for 2 coins (Thumping
        # Snore); so may a Stadium (Slumbering Forest). The larger applies.
        coins = max(self.sleep_checkup_coins.get(active.entity_id, 1),
                    sleep_checkup_coin_count(self.board_state, active))
        flips = [random.choice([0, 1]) for _ in range(coins)]
        woke = all(f == 0 for f in flips)
        self.stat_add(player_id, "headsflipped", flips.count(0))
        self.stat_add(player_id, "tailsflipped", flips.count(1))
        await self.send_game_sequence(
            list(self.players.values()),
            GameSequence.FLIP_TO_WAKE_UP,
            [self._build_msg(
                OutboundMsg.MULTIPLE_COIN_FLIP_WITH_CONTEXT_EFFECT.value,
                {
                    "gameID": self.game_id,
                    "resultLst": flips,
                    "title": {"id": TEXT_SLEEP_CHECK},
                    "gameText": {"id": TEXT_WOKE_UP if woke else TEXT_STILL_ASLEEP},
                    "source": active.entity_id,
                    "targets": [active.entity_id],
                },
            )],
        )
        await self.choreo_pause(3.0)
        if woke:
            await self.send_game_sequence(
                list(self.players.values()),
                GameSequence.REMOVE_SPECIAL_CONDITION,
                # Executor ctor (M.t) indexes the data effects with "Target"
                [self._entity_id_data_effect_msg("Target", active.entity_id),
                 self._remove_single_condition(active, SpecialConditions.ASLEEP)],
            )
        logging.info(
            f"[Session {self.game_id}] Sleep check for {active.entity_id}: "
            f"{'woke up' if woke else 'still Asleep'} ({flips})."
        )
        # Good Sleep (Snorlax): still Asleep after the flip heals all damage.
        if not woke and any(p.heals_when_stays_asleep(active, c)
                            for p, c in active_passives(self.board_state)):
            missing = effective_max_hp(self.board_state, active) - active.get_attribute(AttrID.HP, 0)
            if missing > 0:
                heal_ctx = EffectContext(self, active.owning_player_id or player_id, active, None)
                if await heal_ctx.heal(missing, target=active):
                    await self._flush_effect_runs(heal_ctx)

    async def _broadcast_shuffle_deck(self, player_id: str):
        """Shuffles a player's deck server-side and plays the shuffle animation on both clients.
        """
        self.board_state.shuffle_deck(player_id)
        deck_area = self.board_state.find_player_area(player_id, "deck")
        if not deck_area:
            return
        envelope = self._sequence_envelope(
            EMPTY_SEQUENCE_ID,
            self._build_msg(
                OutboundMsg.SHUFFLED.value,
                {"gameID": self.game_id, "entityID": deck_area.entity_id},
            ),
        )
        await self.broadcast_packet(OutboundMsg.SEQUENCE_MESSAGE.value, envelope)

    async def run_setup_phase(self):
        """Shuffles decks and deals opening hands after the coin flip.

        Per-player GroupedMove children animate both hands in parallel, and
        each viewer's own-card reveals go out BEFORE the bracket (in-bracket
        intros would apply only after the deal, dealing the hand face-down).
        """
        self.game_phase = GamePhase.DEAL_HANDS

        # 1. Shuffle each deck and animate it (turn order = first player first).
        for player_id in self._turn_order():
            await self._broadcast_shuffle_deck(player_id)
        await asyncio.sleep(SHUFFLE_ANIM_SECONDS)

        # 2. Deal the opening hands from the (now shuffled) decks.
        moves_by_player: Dict[str, List[Dict[str, Any]]] = {}
        intros_by_player: Dict[str, List[Dict[str, Any]]] = {}
        for player_id in self._turn_order():
            drawn = self.board_state.draw_cards(player_id, STARTING_HAND_SIZE)
            logging.info(
                f"[Session {self.game_id}] Dealt {len(drawn)} cards to "
                f"{self.players[player_id].screen_name}."
            )
            intros_by_player[player_id] = [
                self._entity_introduced_msg(d["card"]) for d in drawn
            ]
            moves_by_player[player_id] = [
                self._entity_moved_msg(
                    d["entity_id"], d["destination_id"], d["position"]
                )
                for d in drawn
            ]

        grouped_moves = [
            NestedSequence(GameSequence.GROUPED_MOVE, moves_by_player[pid])
            for pid in self._turn_order()
            if moves_by_player.get(pid)
        ]
        if grouped_moves:
            for player_id, player in self.players.items():
                for intro in intros_by_player.get(player_id, []):
                    await player.send_packet(
                        OutboundMsg.SEQUENCE_MESSAGE.value,
                        self._sequence_envelope(EMPTY_SEQUENCE_ID, intro),
                    )
                await self.send_game_sequence(
                    [player],
                    GameSequence.DEAL_INITIAL_HANDS,
                    grouped_moves,
                )

        # Hands are dealt; the mulligan check picks up from here.
        self.game_phase = GamePhase.SETUP_PHASE

    def _going_second(self, player_id: str) -> bool:
        return self.first_player_id is not None and player_id != self.first_player_id

    async def run_mulligan_phase(self):
        """Reshuffles Basic-less opening hands and offers the opponent extra draws."""
        self.game_phase = GamePhase.MULLIGAN_PHASE
        board = self.board_state
        mulligan_counts: Dict[str, int] = {pid: 0 for pid in self.players}
        # player_id -> list of {entity_id: [attribute dicts]} piles, one per mulligan
        reveal_piles: Dict[str, List[Dict[str, Any]]] = {pid: [] for pid in self.players}

        while True:
            needs_mulligan = [
                pid for pid in self._turn_order()
                if not board.setup_active_candidates(pid, self._going_second(pid))
                or await self._chooses_optional_mulligan(pid)
            ]
            if not needs_mulligan:
                break

            for player_id in needs_mulligan:
                if not board.player_has_any_basic(player_id, self._going_second(player_id)):
                    logging.error(
                        f"[Session {self.game_id}] Deck of "
                        f"{self.players[player_id].screen_name} contains no Basic "
                        f"Pokemon; skipping impossible mulligan."
                    )
                    needs_mulligan = None
                    break

                hand_area = board.find_player_area(player_id, "hand")
                deck_area = board.find_player_area(player_id, "deck")
                if not hand_area or not deck_area:
                    continue

                # Snapshot the busted hand for the reveal carousel before it
                # goes back into the deck (attributes travel inline).
                reveal_piles[player_id].append({
                    card.entity_id: card.serialize_attributes()
                    for card in hand_area.children
                })
                mulligan_counts[player_id] += 1
                logging.info(
                    f"[Session {self.game_id}] "
                    f"{self.players[player_id].screen_name} mulligans "
                    f"(#{mulligan_counts[player_id]})."
                )

                # The Mulligan executor (M.v) runs its inner commands strictly
                # sequentially, so the hand-return moves ride a nested
                # GroupedMove bracket to animate back into the deck together.
                back_moves = [
                    self._entity_moved_msg(card.entity_id, deck_area.entity_id, i)
                    for i, card in enumerate(hand_area.children)
                ]
                board.return_hand_to_deck(player_id)
                board.shuffle_deck(player_id)
                await self.send_game_sequence(
                    list(self.players.values()),
                    GameSequence.MULLIGAN,
                    [
                        NestedSequence(GameSequence.GROUPED_MOVE, back_moves),
                        self._build_msg(
                            OutboundMsg.SHUFFLED.value,
                            {"gameID": self.game_id, "entityID": deck_area.entity_id},
                        ),
                    ],
                )
                await asyncio.sleep(SHUFFLE_ANIM_SECONDS)

                await self._broadcast_draw(player_id, STARTING_HAND_SIZE)

            if needs_mulligan is None:
                break

        await self._reveal_mulligans(reveal_piles)
        await self._offer_extra_draws(mulligan_counts)

    async def _chooses_optional_mulligan(self, player_id: str) -> bool:
        """A hand whose only setup placements are non-Basics (Snorlax Doll,
        Talonflame's / Luxray's / Cinderace's Abilities, Electric Start when
        going second) may still mulligan: the player chooses. Never offered
        when the deck holds no true Basic, which would loop forever."""
        board = self.board_state
        if board.basic_pokemon_in_hand(player_id):
            return False
        if not any(board._is_basic_pokemon(c) for c in
                   board.find_player_area(player_id, "deck").children):
            return False
        picked = await self.prompt_player_choice(
            player_id, PROMPT_KEEP_HAND_NO_BASIC,
            [PROMPT_YES, PROMPT_NO], PROMPT_SORT_MULLIGAN,
        )
        return picked == 1

    async def _broadcast_draw(self, player_id: str, count: int):
        """Draws cards server-side and animates them in a Draw bracket on both clients.

        Only the drawing player's bracket carries EntityIntroduced reveals for
        the drawn cards (deck contents are hidden knowledge until drawn); the
        opponent sees face-down moves. The client's Draw executor (m.c) runs
        EntityIntroduced commands first; the moves ride a NESTED GroupedMove
        because flat EntityMoveds get pre-handled and the flip fan's bare
        "Draw" stack misses the path table (default linear curve) -- nested
        moves animate FromDeck|ToHand staggered, like the initial deal.
        """
        drawn = self.board_state.draw_cards(player_id, count)
        if not drawn:
            return
        self.stat_add(player_id, "cardsdrawn", len(drawn))
        nested_moves = NestedSequence(GameSequence.GROUPED_MOVE, [
            self._entity_moved_msg(d["entity_id"], d["destination_id"], d["position"])
            for d in drawn
        ])
        intros = [self._entity_introduced_msg(d["card"]) for d in drawn]
        for pid, player in self.players.items():
            await self.send_game_sequence(
                [player],
                GameSequence.DRAW,
                (intros + [nested_moves]) if pid == player_id else [nested_moves],
            )

    async def _reveal_mulligans(self, reveal_piles: Dict[str, List[Dict[str, Any]]]):
        """Shows each player's mulliganed hands to both clients via the reveal carousel.

        MulliganRevealCardsEffect opens the full-screen MulliganRevealArea
        panel, which introduces the cards from the inline attribute piles and
        un-introduces them again when dismissed, so no hidden information
        leaks past the panel.
        """
        for player_id in self._turn_order():
            piles = reveal_piles.get(player_id) or []
            if not piles:
                continue
            deck_area = self.board_state.find_player_area(player_id, "deck")
            effect = self._build_msg(
                OutboundMsg.MULLIGAN_REVEAL_CARDS_EFFECT.value,
                {
                    "gameID": self.game_id,
                    "player": player_id,
                    "entityIDPiles": piles,
                    "prompt": {"id": TEXT_MULLIGAN_REVEAL_PROMPT},
                    "revealTitle": {"id": f"{self.players[player_id].screen_name} had no Basic Pokémon"},
                    "revealSource": deck_area.entity_id if deck_area else None,
                },
            )
            await self.send_game_sequence(
                list(self.players.values()),
                GameSequence.REVEAL_MULLIGANS,
                [effect],
            )

    async def _offer_extra_draws(self, mulligan_counts: Dict[str, int]):
        """Offers the less-mulliganed player one Yes/No extra draw per net mulligan.

        Uses CustomChoiceRequired (generic R.y button dialog) rather than
        MulliganChoiceRequired: the client contains no UI that can answer a
        MulliganChoiceNode, which would soft-lock the prompt.
        """
        for player_id in self._turn_order():
            opponent_id = self._opponent_id(player_id)
            net_draws = mulligan_counts.get(opponent_id, 0) - mulligan_counts.get(player_id, 0)
            if net_draws <= 0:
                continue
            player = self.players[player_id]
            for i in range(net_draws):
                picked = await self.prompt_player_choice(
                    player_id, PROMPT_MULLIGAN_EXTRA_DRAW,
                    [PROMPT_YES, PROMPT_NO], PROMPT_SORT_MULLIGAN,
                )
                if picked != 0:
                    break
                logging.info(
                    f"[Session {self.game_id}] {player.screen_name} draws an "
                    f"extra card for opponent mulligan ({i + 1}/{net_draws})."
                )
                await self._broadcast_draw(player_id, 1)

    async def run_placement_phase(self):
        """Both players place their Active (required), then their Bench (optional)."""
        self.game_phase = GamePhase.PLACEMENT_PHASE

        done_players: set = set()
        await asyncio.gather(*(
            self._run_state_unit(self._run_active_placement(pid, done_players))
            for pid in self._turn_order()
        ))
        # Barrier reached: clear any lingering "please wait" prompts.
        for player in self.players.values():
            await self._wait_for_connection_resume()
            await self._send_close_pause_prompt(player)

        done_players = set()
        await asyncio.gather(*(
            self._run_state_unit(self._run_bench_placement(pid, done_players))
            for pid in self._turn_order()
        ))
        for player in self.players.values():
            await self._wait_for_connection_resume()
            await self._send_close_pause_prompt(player)

        self.game_phase = GamePhase.PRIZE_DEAL
        await self._wait_for_connection_resume()
        await self._run_state_unit(self._deal_prize_cards())

        await self._wait_for_connection_resume()
        await self._run_state_unit(self._introduce_initial_pokemon())
        self.game_phase = GamePhase.SETUP_COMPLETE
        logging.info(f"[Session {self.game_id}] Setup complete; board is ready for turn 1.")

    # ------------------------------------------------------------------
    # Main turn loop
    # ------------------------------------------------------------------

    async def run_turn_loop(self):
        """Alternates player turns: turn draw, recomputed action offers, End Turn."""
        self.game_phase = GamePhase.TURN_LOOP
        order = self._turn_order()
        if not order:
            return
        active_id = order[self.turn_state.turn_number % len(order)]
        for _ in range(MAX_TURNS):
            await self._wait_for_connection_resume()
            await self._run_state_unit(self._begin_turn(active_id))
            await self._run_player_turn(active_id)
            await self._wait_for_connection_resume()
            await self._run_state_unit(self._fire_end_of_turn_triggers(active_id))
            await self._run_state_unit(self._discard_expiring_tool_cards(active_id))
            await self._run_state_unit(self._resolve_scheduled_knockouts())
            await self._run_state_unit(self._expire_visualizations(
                "end", active_id, self.turn_state.turn_number))
            if self.extra_turn_pending:
                # Star Chronos / Yoga Loop: same player again, no checkup.
                self.extra_turn_pending = False
                continue
            await self._wait_for_connection_resume()
            await self._run_state_unit(self._run_pokemon_checkup(active_id))
            active_id = self._opponent_id(active_id)
        logging.error(
            f"[Session {self.game_id}] MAX_TURNS ({MAX_TURNS}) reached; "
            f"stopping the turn loop."
        )

    async def _begin_turn(self, active_id: str):
        """Advances the turn counter, announces the active player, and draws."""
        # Start-boundary lifetimes follow the actual next player, extra turns
        # included: the number about to begin is this one plus one.
        await self._expire_visualizations("start", active_id, self.turn_state.turn_number + 1)
        self.turn_state.begin_turn(active_id, self.board_state)
        player = self.players[active_id]
        logging.info(
            f"[Session {self.game_id}] Turn {self.turn_state.turn_number} "
            f"begins for {player.screen_name}."
        )

        # A passive may raise the draw (Hall of Fame Belt); drawing fewer
        # than that from a short deck is fine, drawing none is the deck-out.
        drawn = self.board_state.draw_cards(
            active_id, effective_turn_draw(self.board_state, active_id))
        if not drawn:
            # Failing the mandatory turn draw loses the game (deck out).
            await self.end_game(
                self._opponent_id(active_id),
                f"{player.screen_name} has no cards left to draw",
            )
        self.turn_state.turn_draw_entity_ids.update(d["entity_id"] for d in drawn)
        announce = self._build_msg(
            OutboundMsg.ACTIVE_PLAYER_SET.value,
            {"gameID": self.game_id, "accountID": active_id},
        )
        await self.send_game_sequence(
            list(self.players.values()), GameSequence.ACTIVE_PLAYER_SET, [announce],
        )
        # Top-level Draw bracket (never nested inside ActivePlayerSet); the
        # move rides a nested GroupedMove so it animates FromDeck|ToHand
        # instead of the flip fan's default linear curve (no "Draw" path
        # table entry exists).
        if drawn:
            nested_moves = NestedSequence(GameSequence.GROUPED_MOVE, [
                self._entity_moved_msg(d["entity_id"], d["destination_id"], d["position"])
                for d in drawn
            ])
            intros = [self._entity_introduced_msg(d["card"]) for d in drawn]
            for pid, viewer in self.players.items():
                await self.send_game_sequence(
                    [viewer],
                    GameSequence.DRAW,
                    (intros + [nested_moves]) if pid == active_id else [nested_moves],
                )
            # Turn-draw provenance window (Lombre "Top Entry"): the card
            # visually lands in hand first -- accepted approximation of
            # "before you put it into your hand".
            for d in drawn:
                await self._fire_triggered_abilities(
                    active_id, d["card"], Triggers.ON_TURN_DRAWN)

    async def _run_player_turn(self, active_id: str):
        """Offers recomputed legal actions until the player ends their turn."""
        player = self.players[active_id]
        is_ai = isinstance(player, AIPlayer)

        for _ in range(MAX_ACTIONS_PER_TURN):
            await self._wait_for_connection_resume()
            await self._run_state_unit(self._refresh_dynamic_attacks(active_id))
            await self._run_state_unit(self.sync_energy_info())
            await self._run_state_unit(self.reintroduce_former_energy())
            target_map = compute_legal_actions(
                self.board_state, self.turn_state, active_id, self.game_id
            )
            logging.info(
                f"[Session {self.game_id}] Offering {player.screen_name} "
                f"{len(target_map)} legal action(s) on turn "
                f"{self.turn_state.turn_number}."
            )
            if is_ai:
                self.turn_state.auto_select_attack_entity_id = None
                picked = await player.brain.choose_main(self, active_id, target_map)
                if picked is None:
                    logging.info(
                        f"[Session {self.game_id}] {player.screen_name} "
                        "(AI) ends turn."
                    )
                    return
                entry, target_ids = picked
                await self.choreo_pause(
                    max(AI_ACTION_DELAY_SECONDS, self._client_catchup_remaining())
                )
                turn_over = await self._run_state_unit(
                    self._apply_player_action(active_id, entry, target_ids)
                )
                if turn_over:
                    return
                continue

            auto_select = self.turn_state.auto_select_attack_entity_id
            self.turn_state.auto_select_attack_entity_id = None
            offer = self._main_offer_value(
                active_id, target_map, auto_select_entity_id=auto_select
            )
            reply = await self.prompt_selection_message(
                player,
                OutboundMsg.SELECTION_WITH_TARGETS_AND_ACTIONS_REQUIRED.value,
                offer,
                expected_counter=offer["counter"],
                idle_timeout_ms=ACTION_TIMEOUT_MS,
            )
            selection = reply.get("selection")
            if selection is None:
                if reply.get("_timed_out"):
                    logging.info(
                        f"[Session {self.game_id}] {player.screen_name}'s turn "
                        f"was skipped after {ACTION_TIMEOUT_MS // 1000} seconds "
                        "of inactivity."
                    )
                else:
                    logging.info(
                        f"[Session {self.game_id}] {player.screen_name} ends turn."
                    )
                return
            parsed = self._parse_action_reply(selection, target_map)
            if not parsed:
                continue
            entry, target_ids = parsed
            turn_over = await self._run_state_unit(
                self._apply_player_action(active_id, entry, target_ids)
            )
            if turn_over:
                return
        logging.warning(
            f"[Session {self.game_id}] {player.screen_name} hit the per-turn "
            f"action cap ({MAX_ACTIONS_PER_TURN}); forcing end of turn."
        )

    def _main_offer_value(
        self, player_id: str, target_map: List[Dict[str, Any]],
        auto_select_entity_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Builds the main-turn SelectionWithTargetsAndActionsRequired value.

        When `auto_select_entity_id` is set (second strike after Festival Lead
        / Fluffy Barrage), ignoreFirst + sourceID pre-select that Pokemon so
        the attack panel opens immediately.
        """
        return {
            "gameID": self.game_id,
            "counter": self._next_selection_counter(player_id),
            # No prompt: any DisplayText renders as a persistent banner
            # (CanShowPrompt); the turn announcement is ActivePlayerSet.
            "prompt": None,
            "offerLength": ACTION_TIMEOUT_MS,
            "startingTimestamp": int(time.time() * 1000),
            "forced": False,
            "targetType": TARGET_TYPE_MAIN_TURN,
            "ignoreFirst": auto_select_entity_id is not None,
            "selectionParams": {},
            "optimalPlayMap": [],
            "sourceID": auto_select_entity_id,
            "targetMap": target_map,
        }

    def _parse_action_reply(
        self,
        selection: Any,
        target_map: List[Dict[str, Any]],
    ) -> Optional[tuple]:
        """Validates a reply ([[entityID, actionID], [targetResponses]]) against
        the offer; returns (target_map_entry, target_ids) or None to re-offer."""
        if not isinstance(selection, (list, tuple)) or not selection:
            logging.warning(f"[Session {self.game_id}] Malformed action reply: {selection}")
            return None
        head = selection[0]
        if not isinstance(head, (list, tuple)) or len(head) < 2:
            logging.warning(f"[Session {self.game_id}] Malformed action head: {head}")
            return None
        entity_id, action_id = head[0], head[1]
        entry = next(
            (
                e for e in target_map
                if e["entityID"] == entity_id
                and e["selectableAction"]["actionID"] == action_id
            ),
            None,
        )
        if entry is None:
            logging.warning(
                f"[Session {self.game_id}] Reply picked non-offered action "
                f"{action_id} on {entity_id}; re-offering."
            )
            return None
        target_ids: List[str] = []
        if len(selection) > 1 and isinstance(selection[1], (list, tuple)):
            for response in selection[1]:
                if isinstance(response, dict):
                    entities = response.get("entityList") or []
                    if not isinstance(entities, list) or any(
                            not isinstance(entity_id, str) for entity_id in entities):
                        return None
                    target_ids.extend(entities)
        return entry, target_ids

    def _validated_target(
        self, entry: Dict[str, Any], target_ids: List[str]
    ) -> Optional[str]:
        """First replied target that the offer actually declared valid."""
        infos = entry.get("targetInfoLst") or []
        valid = set(infos[0].get("validTargets") or []) if infos else set()
        for target_id in target_ids:
            if target_id in valid:
                return target_id
        return None

    async def _apply_player_action(
        self,
        player_id: str,
        entry: Dict[str, Any],
        target_ids: List[str],
    ) -> bool:
        """Executes a validated action. Returns True if the turn is over."""
        card = self.board_state.get_entity(entry["entityID"])
        if card is None:
            logging.warning(
                f"[Session {self.game_id}] Action on unknown entity "
                f"{entry['entityID']}; re-offering."
            )
            return False
        description = entry["selectableAction"]["description"]
        if description == ACTION_PLAY_POKEMON:
            return bool(await self._execute_play_basic(player_id, card))
        elif description == ACTION_PLAY_LEGEND:
            return bool(await legends.execute_play(self, player_id, card, entry, target_ids))
        elif description == ACTION_PLAY_ENERGY:
            await self._execute_attach_energy(player_id, card, entry, target_ids)
            return self._take_pending_turn_end()
        elif description == ACTION_ATTACH_TOOL:
            await self._execute_attach_tool(player_id, card, entry, target_ids)
        elif description == ACTION_EVOLVE:
            await self._execute_evolve(player_id, card, entry, target_ids)
            return self._take_pending_turn_end()
        elif description == ACTION_USE_TRAINER:
            # A Trainer with play targets may have been dropped on one: the
            # drop must be one of the declared targets (or absent).
            targets = trainer_play_target_ids(self.board_state, player_id, card)
            play_target = None
            if targets is not None:
                if not targets or len(target_ids) > 1:
                    return False
                if target_ids:
                    if (not isinstance(target_ids[0], str) or target_ids[0] not in targets
                            or self._validated_target(entry, target_ids) != target_ids[0]):
                        return False
                    play_target = self.board_state.get_entity(target_ids[0])
            ends = await self._execute_play_trainer(player_id, card, play_target)
            return bool(ends) or self._take_pending_turn_end()
        elif description == ACTION_PLAY_STADIUM:
            await self._execute_play_stadium(player_id, card)
        elif description == ACTION_USE_ABILITY:
            ends = await self._execute_use_ability(player_id, card, entry)
            return bool(ends) or self._take_pending_turn_end()
        elif description == ACTION_USE_ATTACK:
            return await self._execute_attack(player_id, card, entry)
        elif description == ACTION_RETREAT:
            await self._execute_retreat(player_id, card, entry, target_ids)
        else:
            logging.warning(
                f"[Session {self.game_id}] No executor for action "
                f"'{description}'; ignoring."
            )
        return False

    async def _send_play_sequence(self, owner_id: str, sequence_name, moves, reveal_cards):
        """Broadcasts a play bracket, introducing the played cards to non-owners."""
        intros = [self._entity_introduced_msg(c) for c in reveal_cards]
        for pid, viewer in self.players.items():
            if pid == owner_id:
                await self.send_game_sequence([viewer], sequence_name, moves)
                continue
            # Intros ride their own bracket: play executors pick the move
            # animation (l.a) from the card's TYPE before any command in
            # their bracket executes, so attrs must already be applied.
            await self.send_game_sequence(
                [viewer], GameSequence.SERIAL_SEQUENCE, intros
            )
            await self.send_game_sequence([viewer], sequence_name, moves)

    async def _execute_play_basic(self, player_id: str, card):
        """Plays a Basic Pokemon from hand onto the bench."""
        bench_area = self.board_state.find_player_area(player_id, "bench")
        if not bench_area or len(bench_area.children) >= \
                effective_bench_capacity(self.board_state, player_id):
            logging.warning(f"[Session {self.game_id}] Bench unavailable; re-offering.")
            return
        if putting_into_play_blocked(self.board_state, player_id, card):
            logging.warning(
                f"[Session {self.game_id}] {card.entity_id} may not be put into "
                f"play (Eternal Zone); re-offering."
            )
            return
        # Lowest free SLOT, not list length: the client never renumbers bench
        # slots, so a promoted/KO'd Pokemon leaves a gap new arrivals must fill.
        position = self.board_state.free_bench_slot(player_id)
        if not self.board_state.move_card(card.entity_id, bench_area.entity_id):
            return
        self.turn_state.mark_entered_play(card.entity_id)
        if card.get_attribute(AttrID.TRAINER_TYPE) is not None:
            # A fossil bench play is an Item play rules-wise.
            self._record_trainer_played(card)
            self.stat_add(player_id, "trainersplayed")
        logging.info(
            f"[Session {self.game_id}] {self.players[player_id].screen_name} "
            f"benched {card.entity_id}."
        )
        await self._send_play_sequence(
            player_id,
            GameSequence.PLAY_CARD,
            [self._entity_moved_msg(card.entity_id, bench_area.entity_id, position)],
            [card],
        )
        # An evolved Pokemon PUT onto the Bench by its own hand Ability
        # (Swelling Flash) is not "played": no ON_PLAY, and Bench watchers
        # that read "from their hand" (Gapejaw Bog) do not see a hand play.
        put_by_ability = card.get_attribute(AttrID.STAGE) != PokemonStage.BASIC.value
        ends_turn = False
        if not put_by_ability:
            # The Pokemon's own "when you play this Pokemon" Ability and the
            # Stadium's "whenever a Basic is put onto the Bench from hand"
            # (Gapejaw Bog) go off together; the Pokemon's owner orders them.
            # Counters first under Ting-Lu ex's Cursed Land and Lumineon V's
            # Luminous Sign is gone.
            ends_turn = await self._run_play_basic_triggers(player_id, card)
        else:
            await self.fire_pokemon_benched_triggers(player_id, card, from_hand=False)
            # The hand Ability's own follow-up ("If you do, draw 3 cards").
            ends_turn = await self._fire_triggered_abilities(
                player_id, card, Triggers.ON_BENCHED_BY_ABILITY)
        # A Pokemon that lowers a Bench cap the moment it arrives (Sudowoodo's
        # Roadblock caps the opponent at 4) has to shrink that Bench now. Every
        # other path that can change capacity settles through
        # enforce_bench_capacity already; benching a Pokemon did not, so the
        # discard was deferred until some unrelated later action happened to
        # trigger it.
        await self.enforce_bench_capacity()
        return ends_turn

    async def _run_play_basic_triggers(self, player_id: str, card) -> bool:
        """ON_PLAY of the Basic just benched from hand plus the Stadium's
        ON_POKEMON_BENCHED watch, in the owner's order. Triggers without
        trigger_applies run first, as before; True when one ends the turn."""
        def _bench_setup(c):
            c.benching_player_id = player_id
            c.benched_pokemon = card
            c.benched_from_hand = True
        entries = [(player_id, card, a, None) for a in self._abilities_of(card)
                   if a.has_trigger(Triggers.ON_PLAY)]
        area = self.board_state.find_global_area("activeStadium")
        for stadium in list(area.children if area else []):
            entries.extend((player_id, stadium, a, _bench_setup)
                           for a in self._abilities_of(stadium)
                           if a.has_trigger(Triggers.ON_POKEMON_BENCHED))
        ends = [False]
        ordered = []
        for pid, source, ability, setup in entries:
            if getattr(ability, "trigger_applies", None) is None:
                if await self._run_triggered(pid, source, ability, setup):
                    ends[0] = True
                continue

            async def _run(_e=(pid, source, ability, setup)):
                if await self._run_triggered(*_e):
                    ends[0] = True
            ordered.append({
                "title": ability.title,
                "applies": lambda _e=(pid, source, ability, setup): self._trigger_goes_off(*_e),
                "run": _run,
            })
        await self._run_ko_effects_in_order(ordered, player_id, card)
        return ends[0]

    async def _fire_triggered_abilities(self, player_id: str, card, trigger: str,
                                        ctx_setup=None,
                                        ignore_locks: bool = False) -> bool:
        """Runs a card's abilities matching `trigger` (on-play, on-evolve,
        on-knocked-out, between-turns, turn-drawn, taken-as-prize); scans the
        entity's PIE_ABILITIES plus the definition's declared abilities
        (trainers carry no PIE slot -- Dream Ball's prize hook).
        resolve_knockouts already flushed any knockouts the effect caused,
        so the extra call here is empty-safe. Returns True when a resolved
        trigger ends the turn (Climactic Gate's "your turn ends")."""
        ends_turn = False
        for ability in self._abilities_of(card):
            if ability.has_trigger(trigger):
                if await self._run_triggered(player_id, card, ability,
                                             ctx_setup, ignore_locks):
                    ends_turn = True
        return ends_turn

    def _abilities_of(self, card) -> list:
        """The card's PIE_ABILITIES plus its definition's declared abilities.
        For a Pokemon in play, what its Tools / Special Energy grant is read
        live off those cards instead (attached_card_grants): a suppressed
        one (Jamming Tower, Temple of Sinnoh) is left out."""
        seen = set()
        abilities = []
        in_play = isinstance(card, PokemonEntity) and card.owning_player_id is not None \
            and card in self.board_state.pokemon_in_play(card.owning_player_id)
        for entry in card.get_attribute(AttrID.PIE_ABILITIES) or []:
            if not isinstance(entry, dict):
                continue
            ability_id = entry.get("abilityID")
            ability = ABILITIES_BY_ID.get(ability_id) if ability_id else None
            if ability is not None and in_play and ability.is_granted:
                continue
            if ability is not None and ability_id not in seen:
                seen.add(ability_id)
                abilities.append(ability)
        if in_play:
            for _child, ability in attached_card_grants(self.board_state, card):
                if ability.ability_id not in seen:
                    seen.add(ability.ability_id)
                    abilities.append(ability)
        for ability in getattr(def_for(card.archetype_id), "abilities", None) or []:
            if ability.ability_id not in seen:
                seen.add(ability.ability_id)
                abilities.append(ability)
        return abilities

    async def _run_triggered(self, player_id: str, card, ability, ctx_setup=None,
                             ignore_locks: bool = False) -> bool:
        """One triggered ability; True when it ends the turn."""
        # "1 per turn" abilities shared by name across copies (Dark Asset).
        if ability.shared_once_per_turn \
                and ability.shared_once_per_turn in self.turn_state.used_named_abilities:
            return False
        trigger_ctx = await resolve_triggered_ability(
            self, player_id, card, ability, ctx_setup=ctx_setup,
            ignore_locks=ignore_locks)
        # Only a resolved effect (not a declined "you may") consumes the
        # shared-name turn limit.
        if ability.shared_once_per_turn and trigger_ctx is not None \
                and trigger_ctx._messages:
            self.turn_state.used_named_abilities.add(ability.shared_once_per_turn)
        if trigger_ctx is not None and trigger_ctx.knockouts:
            await self.resolve_knockouts(trigger_ctx)
        return bool(trigger_ctx is not None and trigger_ctx.ends_turn)

    def _trigger_goes_off(self, player_id: str, card, ability, ctx_setup) -> bool:
        """A declared trigger_applies that says yes, on an Ability not
        switched off by an Ability lock."""
        applies = getattr(ability, "trigger_applies", None)
        if applies is None:
            return False
        if abilities_disabled(self.board_state, card) and not ability.is_granted:
            return False
        probe = EffectContext(self, player_id, card, ability)
        if ctx_setup is not None:
            ctx_setup(probe)
        return bool(applies(probe))

    async def _run_simultaneous_triggers(self, entries, ctx_setup, chooser_id: str,
                                         shown_card=None) -> None:
        """Triggers set off by one event. Those without trigger_applies run
        first in board order (they check their own text); the ones that
        declare it and go off are ordered by `chooser_id` when there are two
        or more, re-checked after each resolves (a Knock Out ends the rest)."""
        declared = []
        for entry in entries:
            if getattr(entry[2], "trigger_applies", None) is None:
                await self._run_triggered(*entry, ctx_setup)
            else:
                declared.append(entry)
        while True:
            live = [e for e in declared if self._trigger_goes_off(*e, ctx_setup)]
            if not live:
                return
            index = 0
            if len(live) > 1:
                ask = EffectContext(self, chooser_id, None, None)
                index = await ask.present_card_choice(
                    shown_card if shown_card is not None else live[0][1],
                    "Choose which effect to resolve first",
                    [e[2].title for e in live], player_id=chooser_id)
                if not isinstance(index, int) or not 0 <= index < len(live):
                    index = 0
            chosen = live[index]
            declared.remove(chosen)
            await self._run_triggered(*chosen, ctx_setup)

    async def fire_energy_attached_triggers(self, attaching_player_id: str,
                                            energy, receiver):
        """ON_ENERGY_ATTACHED for every in-play Pokemon on BOTH sides
        (Arctozolt observes the opponent's attach); the trigger ctx carries
        attaching_player_id / attached_energy / energy_receiver."""
        def _setup(c):
            c.attaching_player_id = attaching_player_id
            c.attached_energy = energy
            c.energy_receiver = receiver
        trigger = Triggers.ON_ENERGY_ATTACHED
        entries = []
        for pid in self._turn_order():
            for pokemon in list(self.board_state.pokemon_in_play(pid)):
                entries.extend((pid, pokemon, ability)
                               for ability in self._abilities_of(pokemon)
                               if ability.has_trigger(trigger))
        # The Stadium's own watch (Old Cemetery) runs as the attaching player.
        area = self.board_state.find_global_area("activeStadium")
        for stadium in list(area.children if area else []):
            entries.extend((attaching_player_id, stadium, ability)
                           for ability in self._abilities_of(stadium)
                           if ability.has_trigger(trigger))
        # Auto Heal and Gnawing Curse off the same attachment: the player who
        # attached (the receiving Pokemon's owner) picks the order.
        await self._run_simultaneous_triggers(
            entries, _setup, attaching_player_id, shown_card=receiver)
        # "If they attach an Energy card from their hand to the Defending
        # Pokemon, their turn ends" (Lazy Howl): after everything the
        # attachment set off -- a Welder still draws its 3 first.
        if any(passive.ends_turn_on_hand_attach(receiver, attaching_player_id, carrier)
               for passive, carrier in active_passives(self.board_state)):
            self._pending_turn_end = True

    async def _fire_ally_evolved_triggers(self, player_id: str, evolution_card,
                                          pre_evolution):
        """ON_ALLY_EVOLVED for the owner's OTHER in-play Pokemon after a
        hand-played evolution (Eevee's Resonant Evolution); the trigger ctx
        carries evolved_pokemon / evolved_from."""
        def _setup(c):
            c.evolved_pokemon = evolution_card
            c.evolved_from = pre_evolution
        for ally in list(self.board_state.pokemon_in_play(player_id)):
            if ally is evolution_card:
                continue
            await self._fire_triggered_abilities(
                player_id, ally, Triggers.ON_ALLY_EVOLVED, ctx_setup=_setup)

    async def _fire_end_of_turn_triggers(self, active_id: str):
        """END_OF_TURN for the turn player's in-play Pokemon, after their turn
        ends and before the checkup (Radiant Venusaur's Sunny Bloom)."""
        # Several end-of-turn effects that go off together (Quaking
        # Demolition and the Powerglass on the same Great Tusk ex): the turn
        # player, whose Pokemon they are, picks the order.
        entries = [(active_id, pokemon, ability)
                   for pokemon in list(self.board_state.pokemon_in_play(active_id))
                   for ability in self._abilities_of(pokemon)
                   if ability.has_trigger(Triggers.END_OF_TURN)]
        # Abilities that don't declare trigger_applies check their own text
        # and run first, as before.
        ordered = []
        for entry in entries:
            if getattr(entry[2], "trigger_applies", None) is None:
                await self._run_triggered(*entry)
                continue

            async def _run_ability(_entry=entry):
                await self._run_triggered(*_entry)
            ordered.append({
                "title": entry[2].title,
                "applies": lambda _entry=entry: self._trigger_goes_off(*_entry, None),
                "run": _run_ability,
            })
        # "At the end of this turn" effects of cards played this turn
        # (Lillie's Full Force) join the same choice.
        for pending in list(self.turn_state.end_of_turn_effects):
            if pending.get("player_id") != active_id:
                continue

            def _applies(_p=pending):
                test = _p.get("applies")
                return True if test is None else bool(
                    test(EffectContext(self, _p["player_id"], None, None)))

            async def _run_pending(_p=pending):
                ctx = EffectContext(self, _p["player_id"], None, None)
                await _p["effect"](ctx)
                if ctx._messages:
                    await self._flush_effect_runs(ctx)
                if ctx.knockouts:
                    await self.resolve_knockouts(ctx)
            ordered.append({"title": pending["title"], "applies": _applies, "run": _run_pending})
        self.turn_state.end_of_turn_effects = [
            p for p in self.turn_state.end_of_turn_effects if p.get("player_id") != active_id]
        active = self.board_state.active_pokemon(active_id)
        await self._run_ko_effects_in_order(ordered, active_id, active)

    async def _discard_expiring_tool_cards(self, active_id: str):
        """A Tool that reads "discard this card at the end of your
        opponent's turn" -- Bursting Balloon, or a Pokemon card attached as
        a Tool (Klefki's Wonder Lock) -- goes to its owner's discard pile
        when the OTHER player's turn ends. The discard is the Tool's own
        text: Jamming Tower (Tools have no effect) keeps it on, an Ability
        lock does not (it is no Ability)."""
        def _expiring(child) -> bool:
            if getattr(child, "acts_as_tool", False):
                return bool(getattr(child, "discard_at_opponents_turn_end", False))
            return bool(getattr(def_for(child.archetype_id),
                                "discard_at_opponents_turn_end", False))
        due = []
        for pid in self.board_state.player_ids:
            if pid == active_id:
                continue
            for pokemon in self.board_state.pokemon_in_play(pid):
                for child in _stack_descendants(pokemon):
                    if _expiring(child) \
                            and not tool_suppressed(self.board_state, child):
                        due.append((pid, pokemon, child))
        if not due:
            return
        for pid, holder, card in due:
            ctx = EffectContext(self, pid, holder, None)
            await ctx.discard_cards([card])
            await self._flush_effect_runs(ctx)

    async def _resolve_scheduled_knockouts(self):
        """"At the end of your opponent's next turn, the Defending Pokemon
        will be Knocked Out" (Pale Moon-GX).

        Runs after the end-of-turn triggers and before the checkup, so a
        Pokemon that was going to faint here does not first heal or retreat
        its way out at the checkup. The knockout is an EFFECT, not damage:
        it takes Prizes the ordinary way but no attack-damage watcher reads
        it, and a Pokemon that has already left play is simply dropped.
        """
        state = self.turn_state
        await self._resolve_scheduled_counters()
        due = [entity_id for entity_id, turn in state.scheduled_knockouts.items()
               if turn <= state.turn_number]
        if not due:
            return
        ctx = EffectContext(self, state.active_player_id, None, None)
        for entity_id in due:
            state.scheduled_knockouts.pop(entity_id, None)
            pokemon = self.board_state.get_entity(entity_id)
            if pokemon is None or pokemon.owning_player_id is None:
                continue
            if pokemon not in self.board_state.pokemon_in_play(pokemon.owning_player_id):
                continue
            pokemon.set_attribute(AttrID.HP, 0)
            if pokemon not in ctx.knockouts:
                ctx.knockouts.append(pokemon)
        if ctx.knockouts:
            await self.resolve_knockouts(ctx)
            await self.enforce_bench_capacity()

    async def _resolve_scheduled_counters(self):
        """"At the end of your opponent's next turn, put N damage counters on
        the Defending Pokemon" (Permeating Chill). The effect was already
        placed when the attack hit, so nothing that arrived since shields it;
        a Pokemon that has left play is dropped."""
        state = self.turn_state
        due = [(entity_id, value) for entity_id, value in state.scheduled_counters.items()
               if value[0] <= state.turn_number]
        for entity_id, (_turn, counters, player_id, source_id) in due:
            state.scheduled_counters.pop(entity_id, None)
            pokemon = self.board_state.get_entity(entity_id)
            if pokemon is None or pokemon.owning_player_id is None:
                continue
            if pokemon not in self.board_state.pokemon_in_play(pokemon.owning_player_id):
                continue
            source = self.board_state.get_entity(source_id) if source_id else None
            if source is None:
                if await self._apply_raw_damage(pokemon, counters * 10,
                                                GameSequence.GROUPED_MOVE.value):
                    await self._resolve_raw_knockout(pokemon)
                    await self.enforce_bench_capacity()
                continue
            ctx = EffectContext(self, player_id, source, None)
            await ctx.deal_damage(counters * 10, target=pokemon, as_counters=True)
            if ctx._messages:
                await self._flush_effect_runs(ctx)
            if ctx.knockouts:
                await self.resolve_knockouts(ctx)
                await self.enforce_bench_capacity()

    async def _fire_stadium_triggers(self, acting_player_id: str, trigger: str,
                                     ctx_setup=None):
        """Declared-ability triggers on the in-play Stadium (Old Cemetery);
        ctx.player_id is the ACTING player so counters on that player's own
        Pokemon are never shielded as opposing effects."""
        area = self.board_state.find_global_area("activeStadium")
        for stadium in list(area.children if area else []):
            await self._fire_triggered_abilities(
                acting_player_id, stadium, trigger, ctx_setup=ctx_setup)

    async def fire_pokemon_benched_triggers(self, benching_player_id: str,
                                            pokemon, from_hand: bool = True):
        """ON_POKEMON_BENCHED: a manual from-hand bench play, or (from_hand
        False) an effect putting a Pokemon onto the Bench. The watcher decides
        which it cares about -- Gapejaw Bog only the from-hand play, Risky
        Ruins every benching during that player's turn."""
        def _setup(c):
            c.benching_player_id = benching_player_id
            c.benched_pokemon = pokemon
            c.benched_from_hand = from_hand
        await self._fire_stadium_triggers(
            benching_player_id, Triggers.ON_POKEMON_BENCHED, _setup)

    async def fire_move_to_bench_triggers(self, pokemon):
        """ON_MOVE_TO_BENCH (Palafin's Zero to Hero): the Pokemon just left
        its owner's Active Spot for their Bench, during the owner's turn."""
        if pokemon is None or pokemon.owning_player_id is None:
            return
        if pokemon.owning_player_id != self.turn_state.active_player_id:
            return
        if pokemon._containing_area_name() != "bench":
            return
        await self._fire_triggered_abilities(
            pokemon.owning_player_id, pokemon, Triggers.ON_MOVE_TO_BENCH)
        # The other side watching it (Team Rocket's Dugtrio's Holes).
        def _setup(c, moved=pokemon):
            c.moved_pokemon = moved
        others = [pid for pid in self.board_state.player_ids if pid != pokemon.owning_player_id]
        await self._fire_watchers(others, Triggers.ON_OPPONENT_MOVE_TO_BENCH, _setup,
                                  pokemon.owning_player_id)

    async def _fire_watchers(self, player_ids, trigger, ctx_setup, chooser_id, exclude=None):
        """`trigger` on every in-play Pokemon of `player_ids` (but `exclude`),
        honoring each Ability's trigger_applies."""
        entries = [(pid, watcher, ability)
                   for pid in player_ids
                   for watcher in list(self.board_state.pokemon_in_play(pid)) if watcher is not exclude
                   for ability in self._abilities_of(watcher) if ability.has_trigger(trigger)]
        if entries:
            await self._run_simultaneous_triggers(entries, ctx_setup, chooser_id)

    async def fire_opponent_retreat_triggers(self, retreating_player_id: str,
                                             retreated, new_active):
        """ON_OPPONENT_RETREAT for the retreating player's opponent's in-play
        Pokemon (Toxapex Toxic Spikes) after a retreat completes."""
        def _setup(c):
            c.retreating_player_id = retreating_player_id
            c.retreated_pokemon = retreated
            c.new_active = new_active
        opp_id = self._opponent_id(retreating_player_id)
        for pokemon in list(self.board_state.pokemon_in_play(opp_id)):
            await self._fire_triggered_abilities(
                opp_id, pokemon, Triggers.ON_OPPONENT_RETREAT, ctx_setup=_setup)

    async def fire_move_to_active_triggers(self, pokemon):
        """ON_MOVE_TO_ACTIVE (Cinderace Libero, Wyrdeer V, Iron Valiant ex),
        at most once per entity per turn regardless of how often it
        re-enters the Active spot.

        Every printing reads "Once during YOUR turn, when this Pokemon moves
        from your Bench to the Active Spot", so the owner must be the turn
        player: an opponent's Boss's Orders, or a promotion after a KO on
        their turn, moves the Pokemon up without firing it.
        """
        if pokemon is None:
            return
        ts = self.turn_state
        owner_id = pokemon.owning_player_id
        if not owner_id or owner_id != ts.active_player_id:
            return
        # Benched allies watching the move (Latios's Lustrous Assist).
        def _ally_setup(c, moved=pokemon):
            c.moved_pokemon = moved
        await self._fire_watchers([owner_id], Triggers.ON_ALLY_MOVE_TO_ACTIVE, _ally_setup,
                                  owner_id, exclude=pokemon)
        # The other side watching it (Mismagius ex's Swirling Prose).
        others = [pid for pid in self.board_state.player_ids if pid != owner_id]
        await self._fire_watchers(others, Triggers.ON_OPPONENT_MOVE_TO_ACTIVE, _ally_setup, owner_id)
        if pokemon.entity_id in ts.on_move_to_active_fired:
            return
        ts.on_move_to_active_fired.add(pokemon.entity_id)
        await self._fire_triggered_abilities(
            owner_id, pokemon, Triggers.ON_MOVE_TO_ACTIVE)

    async def _execute_attach_energy(self, player_id, card, entry, target_ids):
        """Attaches an energy card underneath the chosen Pokemon, honoring the
        definition's attach hooks (cost, restrictions, on-attach effects)."""
        target_id = self._validated_target(entry, target_ids)
        if not target_id:
            logging.warning(
                f"[Session {self.game_id}] Energy attach without a valid "
                f"target ({target_ids}); re-offering."
            )
            return
        target = self.board_state.get_entity(target_id)
        if target is None:
            return
        definition = def_for(card.archetype_id)
        if definition is not None and getattr(definition, "attach_to", None) \
                and not definition.attach_to(target):
            logging.warning(
                f"[Session {self.game_id}] Energy {card.entity_id} may not "
                f"attach to {target_id}; re-offering."
            )
            return

        # Slimy Room tax: the flip runs before anything else; tails discards
        # the energy instead of attaching -- per the card text this does NOT
        # use up the turn's energy attachment.
        taxer = energy_attach_taxer(self.board_state, player_id, card, target)
        if taxer is not None and \
                not await self._resolve_attach_tax_flip(player_id, card, taxer):
            return

        # Attach cost (e.g. Aurora's discard) resolves first; declining the
        # cost cancels the attach and the action re-offers.
        cost_ctx = await resolve_energy_attach_cost(self, player_id, card, target)
        if cost_ctx is None:
            logging.info(
                f"[Session {self.game_id}] Attach cost declined for "
                f"{card.entity_id}; attach cancelled."
            )
            return
        await self._flush_effect_runs(cost_ctx, GameSequence.GROUPED_MOVE.value)

        max_before = effective_max_hp(self.board_state, target)
        position = len(target.children)
        if not self.board_state.attach_card(card.entity_id, target_id):
            return
        self.turn_state.energy_attached = True
        self.stat_add(player_id, "energyplayed")
        logging.info(
            f"[Session {self.game_id}] {self.players[player_id].screen_name} "
            f"attached energy {card.entity_id} to {target_id}."
        )
        # PlayCard (not PlayEnergy): only executors that WrapSequence get the
        # l.a attach animation; the PlayEnergy executor runs moves raw.
        # No reveal: l.a animates hand->pokemon directly (center-origin is
        # only for cards played from hidden zones like the deck).
        await self._send_play_sequence(
            player_id,
            GameSequence.PLAY_CARD,
            [self._entity_moved_msg(card.entity_id, target_id, position)],
            [card],
        )
        await self._refresh_max_hp(target, max_before)
        if definition is not None and getattr(definition, "granted_abilities", None):
            await self.refresh_granted_abilities(target)

        attach_ctx = await resolve_energy_on_attach(self, player_id, card, target)
        if attach_ctx is not None:
            await self._flush_effect_runs(attach_ctx)
            await self.resolve_knockouts(attach_ctx)
        # A manual attach from hand is what ON_ENERGY_ATTACHED observes.
        await self.fire_energy_attached_triggers(player_id, card, target)
        await self._offer_alpha_growth(player_id, target)

    async def _offer_alpha_growth(self, player_id, target):
        """alpha Growth: attaching an Energy card from the hand to this
        Pokemon may attach 2 -- the second goes to the same Pokemon at once,
        through the same manual-attach path."""
        if getattr(self, "_alpha_growth_running", False):
            return
        from spirit.game.card_effects.ancient_traits import ALPHA_GROWTH, has_ancient_trait
        if target.parent is None or target._containing_area_name() not in (
                "activePokemonArea", "bench"):
            return
        if not has_ancient_trait(target, ALPHA_GROWTH) and not any(
                p.allows_second_energy_attach(target, c)
                for p, c in active_passives(self.board_state)):
            return
        if self.turn_state.attach_restricted(target.entity_id):
            return
        hand = self.board_state.find_player_area(player_id, "hand")
        candidates = []
        for c in (hand.children if hand else []):
            if not isinstance(c, EnergyEntity):
                continue
            if self.turn_state.play_locked(player_id, c)                     or trainer_play_blocked(self.board_state, player_id, c):
                continue
            definition = def_for(c.archetype_id)
            condition = getattr(definition, "attach_condition", None)
            if condition is not None and not condition(self.board_state, player_id):
                continue
            attach_to = getattr(definition, "attach_to", None)
            if attach_to is not None and not attach_to(target):
                continue
            candidates.append(c)
        if not candidates:
            return
        ask = EffectContext(self, player_id, target, None)
        picks = await ask.choose_cards(
            candidates, 1, minimum=0,
            prompt="α Growth: attach another Energy card to this Pokémon?")
        if not picks:
            return
        self._alpha_growth_running = True
        try:
            await self._execute_attach_energy(
                player_id, picks[0], {"targetInfoLst": [{"validTargets": [target.entity_id]}]},
                [target.entity_id])
        finally:
            self._alpha_growth_running = False

    async def _resolve_attach_tax_flip(self, player_id: str, energy, taxer) -> bool:
        """Slimy Room flip on a manual energy attach: heads (True) proceeds;
        tails discards the energy from hand (revealed) and returns False."""
        flip = random.choice([0, 1])
        if coin_flips_forced_tails(self.board_state, player_id):
            flip = 1  # Contrary: the opponent's in-turn coins are all tails
        heads = flip == 0
        self.stat_add(player_id, "headsflipped", 1 if heads else 0)
        self.stat_add(player_id, "tailsflipped", 0 if heads else 1)
        name = taxer.get_attribute(AttrID.NAME)
        title = name.get("id", "") if isinstance(name, dict) else (name or "")
        await self.send_game_sequence(
            list(self.players.values()), GameSequence.POKE_ABILITY,
            [self._build_msg(
                OutboundMsg.MULTIPLE_COIN_FLIP_WITH_CONTEXT_EFFECT.value,
                {
                    "gameID": self.game_id,
                    "resultLst": [flip],
                    "title": {"id": title or TEXT_ATTACH_TAX_CHECK},
                    "gameText": {"id": TEXT_ATTACH_TAX_OK if heads
                                 else TEXT_ATTACH_TAX_DISCARD},
                    "source": taxer.entity_id,
                    "targets": [taxer.entity_id],
                },
            )],
        )
        await self.choreo_pause(2.5)
        if heads:
            return True
        discard = self.board_state.find_player_area(player_id, "discard")
        if discard is not None:
            position = len(discard.children)
            if self.board_state.move_card(energy.entity_id, discard.entity_id):
                # Entering a public pile reveals the card to the opponent.
                opponent = self.players.get(self._opponent_id(player_id))
                if opponent is not None:
                    await self.send_game_sequence(
                        [opponent], GameSequence.SERIAL_SEQUENCE,
                        [self._entity_introduced_msg(energy)],
                    )
                await self.send_game_sequence(
                    list(self.players.values()), GameSequence.GROUPED_MOVE,
                    [self._entity_moved_msg(
                        energy.entity_id, discard.entity_id, position)],
                )
        return False

    async def _refresh_max_hp(self, pokemon, max_before: int):
        """Re-broadcasts HP after a stack change shifted a max-HP bonus
        (e.g. Heat Fire Energy's +20): damage taken stays constant."""
        max_after = effective_max_hp(self.board_state, pokemon)
        self._effective_max_seen[pokemon.entity_id] = max_after
        delta = max_after - max_before
        if delta == 0:
            return
        current = pokemon.get_attribute(AttrID.HP, 0) + delta
        pokemon.set_attribute(AttrID.HP, max(0, current))
        envelope = self._sequence_envelope(
            EMPTY_SEQUENCE_ID,
            self._build_msg(
                OutboundMsg.ATTRIBUTE_MODIFIED.value,
                {
                    "gameID": self.game_id,
                    "entityID": pokemon.entity_id,
                    "attribute": {
                        "name": AttrID.HP.value,
                        "value": max(0, current),
                        "originalValue": max_after,
                        "modValue": None,
                    },
                },
            ),
        )
        await self.broadcast_packet(OutboundMsg.SEQUENCE_MESSAGE.value, envelope)
        if current <= 0:
            ctx = EffectContext(self, pokemon.owning_player_id or "", pokemon, None)
            ctx.knockouts.append(pokemon)
            await self.resolve_knockouts(ctx)

    async def _broadcast_entity_attribute(self, entity, attr: AttrID, value: Any):
        """Sets `attr` on `entity` and broadcasts a standalone AttributeModified
        to both viewers; the client re-renders on the version bump."""
        entity.set_attribute(attr, value)
        envelope = self._sequence_envelope(
            EMPTY_SEQUENCE_ID,
            self._build_msg(
                OutboundMsg.ATTRIBUTE_MODIFIED.value,
                {
                    "gameID": self.game_id,
                    "entityID": entity.entity_id,
                    "attribute": {
                        "name": attr.value,
                        "value": value,
                        "originalValue": value,
                        "modValue": None,
                    },
                },
            ),
        )
        await self.broadcast_packet(OutboundMsg.SEQUENCE_MESSAGE.value, envelope)

    def _pie_ability_entries(self, pokemon: PokemonEntity) -> List[Dict[str, Any]]:
        """`pokemon`'s canonical PIE_ABILITIES: printed entries, every attached
        tool's granted_abilities (Forest Seal Stone), and passive-granted
        dynamic attacks (Ditto, Memory Capsule) deduped by title+text."""
        definition = def_for(pokemon.archetype_id)
        entries = [a.to_dict() for a in (getattr(definition, "abilities", None) or [])]
        # BREAK Evolution rule: "retains the attacks, Abilities, Weakness,
        # Resistance, and Retreat Cost of its previous Evolution". The attacks
        # and Abilities are the previous Evolution's own rows, mirrored onto
        # the BREAK so the panel offers them and their passives ride the BREAK
        # (and answer to ability locks like any printed Ability).
        previous = self._break_previous_evolution(pokemon)
        if previous is not None:
            previous_def = def_for(previous.archetype_id)
            entries.extend(a.to_dict() for a in
                           (getattr(previous_def, "abilities", None) or []))
        for child in pokemon.children:
            child_def = def_for(child.archetype_id)
            grants = getattr(child_def, "granted_abilities", None) or []
            # A jammed tool / suppressed Special Energy has "no effect": its
            # grants drop out of the attr (re-synced by _refresh_dynamic_attacks
            # before every offer).
            if grants and (
                tool_suppressed(self.board_state, child)
                or special_energy_suppressed(self.board_state, child)
            ):
                continue
            for granted in grants:
                entries.append(granted.to_dict())
        # Dedupe on the full printed identity: same-named attacks with a
        # different cost/damage are genuinely distinct grants and both offer.
        def _identity(e: Dict[str, Any]):
            return (
                (e.get("title") or {}).get("id"),
                (e.get("gameText") or {}).get("id"),
                tuple(sorted((e.get("cost") or {}).items())),
                e.get("damage"), e.get("amountOperator"),
            )
        seen = {_identity(e) for e in entries}
        borrowed = []
        for attack in granted_extra_attacks(self.board_state, pokemon):
            row = attack.to_dict()
            key = _identity(row)
            if key not in seen:
                seen.add(key)
                borrowed.append(row)
        # The panel is a fixed list: borrowed attacks that would run it off
        # the screen (Memory Spiral with a full Bench) collapse into one row
        # that opens the scrollable attack-choice list when declared.
        if borrowed and len(entries) + len(borrowed) > PANEL_ROW_LIMIT:
            entries.append(borrowed_attacks_row(pokemon.entity_id, len(borrowed)))
        else:
            entries.extend(borrowed)
        return entries

    def _break_previous_evolution(self, pokemon: PokemonEntity):
        """For a BREAK Evolution in play, the tucked card it evolved from
        (the one its evolves_from names); None for anything else."""
        if pokemon.get_attribute(AttrID.STAGE) != PokemonStage.BREAK.value:
            return None
        wanted = pokemon.get_attribute(AttrID.EVOLUTION_LOGIC_FROM)
        for child in pokemon.children:
            if is_stacked_pokemon(child)                     and child.get_attribute(AttrID.EVOLUTION_LOGIC_NAME) == wanted:
                return child
        return None

    # The printed stats a BREAK Evolution takes over from its previous
    # Evolution the moment it evolves, and gives back when it leaves play.
    _BREAK_RETAINED_ATTRS = (
        AttrID.WEAKNESS_TYPES, AttrID.WEAKNESS_AMOUNT,
        AttrID.RESISTANCE_TYPES, AttrID.RESISTANCE_AMOUNT,
        AttrID.RETREAT_COST,
    )

    async def refresh_granted_abilities(self, pokemon: PokemonEntity):
        """Rebroadcasts `pokemon`'s canonical PIE_ABILITIES (also sheds any
        injected copy-attack rows)."""
        await self._broadcast_entity_attribute(
            pokemon, AttrID.PIE_ABILITIES, self._pie_ability_entries(pokemon)
        )

    async def _refresh_dynamic_attacks(self, player_id: str):
        """Syncs the Active's PIE_ABILITIES before each offer so dynamic
        attack grants (discard/stack contents changed) stay panel-resolvable."""
        active = self.board_state.active_pokemon(player_id)
        if active is None:
            return
        entries = self._pie_ability_entries(active)
        if entries != (active.get_attribute(AttrID.PIE_ABILITIES) or []):
            await self._broadcast_entity_attribute(
                active, AttrID.PIE_ABILITIES, entries
            )

    async def sync_energy_info(self):
        """Syncs each in-play Energy's client-facing ENERGY_INFO to its live
        provided options before an offer. The client's retreat-cost tray
        tallies that attribute on its own (S.y.EnergyProvidedCount = the
        longest option), so a Counter Energy printed as one [C] but paying
        2 right now had its Done button dead at a cost of 2. The printed
        options are stashed on the entity (printed_energy_options) so the
        passives keep reading the card, not the last sync; an Energy that
        left play gets its printed value back.
        """
        live_ids = set()
        for player_id in self.players:
            for pokemon in self.board_state.pokemon_in_play(player_id):
                for energy in self.board_state.attached_energies(pokemon):
                    live_ids.add(energy.entity_id)
                    live = energy_provided_options(self.board_state, energy)
                    info = energy.get_attribute(AttrID.ENERGY_INFO) or {}
                    if live == info.get("options", []):
                        continue
                    if getattr(energy, "printed_energy_options", None) is None:
                        energy.printed_energy_options = [
                            list(o) for o in info.get("options", [])]
                        self._energy_info_synced.add(energy.entity_id)
                    await self._broadcast_entity_attribute(
                        energy, AttrID.ENERGY_INFO, {"options": live})
        for entity_id in list(self._energy_info_synced):
            if entity_id in live_ids:
                continue
            energy = self.board_state.get_entity(entity_id)
            self._energy_info_synced.discard(entity_id)
            if energy is None:
                continue
            printed = getattr(energy, "printed_energy_options", None)
            energy.printed_energy_options = None
            # A Pokemon that rode as an Energy (Buzzap Thunder) is a Pokemon
            # card again off the stack: nothing to restore on it.
            if printed is not None and (
                    not isinstance(energy, PokemonEntity)
                    or getattr(energy, "acts_as_energy", False)):
                await self._broadcast_entity_attribute(
                    energy, AttrID.ENERGY_INFO, {"options": printed})

    async def sync_player_visualizations(self):
        """Rewrites each player's persistent status rows (attr 200370 on their
        PlayerEntity) from the passives currently in play.

        Recomputed rather than pushed and popped, so a Stadium that leaves play
        takes its rows with it. Only broadcasts on change, so the common case --
        no passive contributing any -- costs a comparison per player."""
        for player_id in self.players:
            entity = self.board_state.find_player_entity(player_id)
            if entity is None:
                continue
            rows = player_visualizations(self.board_state, player_id)
            if rows != (entity.get_attribute(AttrID.SPECIAL_VISUALIZATIONS) or []):
                await self._broadcast_entity_attribute(
                    entity, AttrID.SPECIAL_VISUALIZATIONS, rows
                )

    async def add_turn_stat_visualization(
        self, pokemon: PokemonEntity, arrow: "VisualizationArrow | str",
        display_type: "VisualizationType | str",
        source_name: str, card_text: Optional[str] = None,
    ):
        """Adds a stat-modifier PiP (attr 200370) to `pokemon` for the rest of
        the turn (Power Tablet's damage boost). arrow: "Positive" (green up) /
        "Negative" (red down); display_type: a VisualizationTypes member name
        (must be non-null -- s.F derefs .Value unguarded)."""
        await self.add_visualization(
            pokemon, arrow, display_type, source_name,
            VisualizationLifetime.CURRENT_TURN,
            self.turn_state.active_player_id, card_text,
        )

    async def add_visualization(
        self, pokemon, arrow: "VisualizationArrow | str",
        display_type: "VisualizationType | str", source_name: str,
        lifetime: VisualizationLifetime, player_id: str,
        card_text: Optional[str] = None,
    ) -> str:
        """Registers one PiP with an explicit lifetime (Spirit-PTCGO
        52bff77e); returns a handle for remove_visualization. The arrow and
        display type are validated against the client's vocabulary."""
        if not isinstance(lifetime, VisualizationLifetime):
            raise TypeError("lifetime must be a VisualizationLifetime")
        arrow = VisualizationArrow(arrow).value
        display_type = VisualizationType(display_type).value
        if card_text is not None and not isinstance(card_text, str):
            raise TypeError("card_text must be a string or None")
        if player_id not in self.players:
            raise ValueError("visualization player must belong to the match")
        if not self._visualization_target_in_play(pokemon):
            raise ValueError("visualization target must be a live in-play Pokemon")
        if not display_type or not source_name:
            raise ValueError("display_type and source_name must be nonempty")
        viz: Dict[str, Any] = {
            "displayType": display_type,
            "arrow": arrow,
            "sourceName": {"id": source_name},
        }
        if card_text:
            viz["cardText"] = {"id": card_text}
        current = list(pokemon.get_attribute(AttrID.SPECIAL_VISUALIZATIONS) or [])
        current.append(viz)
        handle = str(uuid.uuid4())
        self._visualizations[handle] = Visualization(
            pokemon.entity_id, viz, lifetime, player_id,
            self._opponent_id(player_id), self.turn_state.turn_number,
        )
        await self._broadcast_entity_attribute(
            pokemon, AttrID.SPECIAL_VISUALIZATIONS, current
        )
        return handle

    def _visualization_target_in_play(self, entity) -> bool:
        """A live Pokemon standing on the board (a tucked stage counts
        through the Pokemon on top of it)."""
        if not isinstance(entity, PokemonEntity) \
                or self.board_state.get_entity(entity.entity_id) is not entity:
            return False
        while isinstance(entity.parent, PokemonEntity):
            entity = entity.parent
        return entity.parent is not None and entity.parent.get_attribute(AttrID.NAME) in (
            "bench", "activePokemonArea")

    async def remove_visualization(self, handle: str) -> bool:
        """Removes one tracked PiP by handle, leaving identical-looking ones."""
        record = self._visualizations.pop(handle, None)
        if record is None:
            return False
        entity = self.board_state.get_entity(record.entity_id)
        if entity is not None:
            remaining = [v for v in (entity.get_attribute(AttrID.SPECIAL_VISUALIZATIONS) or [])
                         if v is not record.payload]
            await self._broadcast_entity_attribute(entity, AttrID.SPECIAL_VISUALIZATIONS, remaining)
        return True

    async def _expire_visualizations(self, event: str, player_id: str, turn_number: int):
        """Expires PiPs at a turn boundary ("start"/"end" of `player_id`'s
        turn `turn_number`), and any whose Pokemon is no longer in play."""
        for handle, record in list(self._visualizations.items()):
            entity = self.board_state.get_entity(record.entity_id)
            if (not self._visualization_target_in_play(entity)
                    or record.expires(event, player_id, turn_number)
                    or (event == "start" and record.lifetime is VisualizationLifetime.CURRENT_TURN
                        and turn_number > record.created_turn)):
                await self.remove_visualization(handle)

    def _clear_entity_visualizations_msg(self, entity) -> Optional[Dict[str, Any]]:
        """Drops every managed PiP on `entity` (it left play, e.g. was
        knocked out -- the client keeps rendering attr 200370 on discarded
        cards) and returns the AttributeModified to ride its leave-play
        bracket, or None. Retreat/switch keep the PiP: the buff still applies
        on the bench, so those callers do NOT invoke this."""
        handles = [h for h, record in self._visualizations.items()
                   if record.entity_id == entity.entity_id]
        added = [self._visualizations.pop(h).payload for h in handles]
        if not added:
            return None
        remaining = [
            v for v in (entity.get_attribute(AttrID.SPECIAL_VISUALIZATIONS) or [])
            if not any(v is payload for payload in added)
        ]
        entity.set_attribute(AttrID.SPECIAL_VISUALIZATIONS, remaining)
        return self._build_msg(
            OutboundMsg.ATTRIBUTE_MODIFIED.value,
            {
                "gameID": self.game_id,
                "entityID": entity.entity_id,
                "attribute": {
                    "name": AttrID.SPECIAL_VISUALIZATIONS.value,
                    "value": remaining,
                    "originalValue": remaining,
                    "modValue": None,
                },
            },
        )

    def _clear_departed_visualizations(self, entity) -> List[Dict[str, Any]]:
        """The clear messages for a card that left play and for any stage
        tucked under it (a devolved-away or swapped-out stack)."""
        messages = []
        if not self._visualization_target_in_play(entity):
            msg = self._clear_entity_visualizations_msg(entity)
            if msg is not None:
                messages.append(msg)
        for child in entity.children:
            messages.extend(self._clear_departed_visualizations(child))
        return messages

    async def _prompt_ability_panel(
        self, player_id: str, source: BoardEntity,
        titles: List[Dict[str, Any]], choices: List[Dict[str, Any]],
        prompt: Optional[str], count: int,
    ) -> Optional[int]:
        """Floating-ability-panel TEXT-button flow (client command R.U):
        `titles`/`choices` are the per-button name/body lines."""
        node = {
            "name": "CustomChoiceAsAbilitySelectTargetInformation",
            "selected": True,
            "targetPrompt": {"id": prompt or ""},
            "sortType": None,
            "titles": titles,
            "choices": choices,
        }
        return await self._send_panel_offer(player_id, source, node, count)

    async def _send_panel_offer(
        self, player_id: str, source: BoardEntity,
        node: Dict[str, Any], count: int,
    ) -> Optional[int]:
        """Sends a custom-choice panel node behind a FORCED ignoreFirst
        SelectionWithTargetsRequired: the root auto-selects `source` and the
        node's command opens the panel immediately. forced+ignoreFirst makes
        the node's mayCancel FALSE client-side -- the cancel shield stays
        disabled and every cancel path no-ops, so the pick cannot be backed
        out of. Reply rides an IntTargetResponse (`amount` = button index);
        returns the index in [0, count) or None if unresolved."""
        player = self.players[player_id]
        counter = self._next_selection_counter(player_id)
        offer = {
            "gameID": self.game_id,
            "counter": counter,
            "prompt": None,
            "offerLength": TURN_OFFER_LENGTH_MS,
            "startingTimestamp": int(time.time() * 1000),
            "forced": True,
            "targetType": node["name"],
            "ignoreFirst": True,
            "selectionParams": {},
            "optimalPlayMap": [],
            "sourceID": source.entity_id,
            "targetMap": {source.entity_id: [node]},
        }
        reply = await self.prompt_selection_message(
            player,
            OutboundMsg.SELECTION_WITH_TARGETS_REQUIRED.value,
            offer,
            expected_counter=counter,
        )
        selection = reply.get("selection")
        responses = selection.get("targetResponses") or [] \
            if isinstance(selection, dict) else []
        for response in responses:
            if isinstance(response, dict):
                idx = response.get("amount")
                if isinstance(idx, int) and 0 <= idx < count:
                    return idx
        return None

    async def prompt_attack_selection(
        self, player_id: str, source: PokemonEntity,
        candidates: List[Any], prompt: Optional[str] = None,
    ) -> Optional[int]:
        """Presents `candidates` [(pokemon, attack)] as FULL attack rows (cost
        pips, damage, owner type) in the floating panel on `source`, returning
        the chosen index (None if unresolved). The forced offer makes the pick
        mandatory: once the copy attack is declared it cannot be cancelled."""
        player = self.players[player_id]
        if isinstance(player, AIPlayer) or not candidates:
            return 0 if candidates else None
        node = copy_attack_choice_node(
            source.entity_id, candidates, prompt or ""
        )
        return await self._send_panel_offer(
            player_id, source, node, len(candidates)
        )

    async def prompt_choice_panel(
        self, player_id: str, source: BoardEntity, options: List[str],
        prompt: Optional[str] = None, descriptions: Optional[List[str]] = None,
    ) -> int:
        """Presents a "Choose 1"-style menu as buttons in the floating ability
        panel on `source` (any card in play, e.g. a Supporter on activeTrainer),
        matching how the original client renders trainer option menus. Returns
        the chosen index (defaults to 0 for AI/unresolved)."""
        player = self.players[player_id]
        if isinstance(player, AIPlayer) or not options:
            return 0
        titles = [{"id": option} for option in options]
        bodies = descriptions if descriptions and len(descriptions) == len(options) \
            else [""] * len(options)
        choices = [{"id": body} for body in bodies]
        idx = await self._prompt_ability_panel(
            player_id, source, titles, choices, prompt, len(options)
        )
        return idx if idx is not None else 0

    async def _execute_attach_tool(self, player_id, card, entry, target_ids):
        """Attaches a Pokemon Tool underneath the chosen Pokemon (one each)."""
        target_id = self._validated_target(entry, target_ids)
        target = self.board_state.get_entity(target_id) if target_id else None
        if target is None or tool_slots_free(self.board_state, target) <= 0:
            logging.warning(
                f"[Session {self.game_id}] Tool attach without a valid "
                f"target ({target_ids}); re-offering."
            )
            return
        if not await self._trainer_use_flip(player_id, card):
            return
        max_before = effective_max_hp(self.board_state, target)
        position = len(target.children)
        home = card.owning_player_id
        if not self.board_state.attach_card(card.entity_id, target_id):
            return
        if home is not None and target.owning_player_id != home:
            # Team Flare Hyper Gear on the opponent's Pokemon: attaching
            # hands the entity to that side, so remember whose card it is.
            card.home_player_id = home
        logging.info(
            f"[Session {self.game_id}] {self.players[player_id].screen_name} "
            f"attached tool {card.entity_id} to {target_id}."
        )
        # PlayCard for the WrapSequence attach FX (the PlayTool executor is a
        # bare passthrough that plays moves raw).
        await self._send_play_sequence(
            player_id,
            GameSequence.PLAY_CARD,
            [self._entity_moved_msg(card.entity_id, target_id, position)],
            [card],
        )
        await self._refresh_max_hp(target, max_before)
        await self.refresh_granted_abilities(target)
        attach_ctx = await resolve_tool_on_attach(self, player_id, card, target)
        if attach_ctx is not None:
            await self._flush_effect_runs(attach_ctx)
            await self.resolve_knockouts(attach_ctx)

        def _tool_setup(c):
            c.attaching_player_id = player_id
            c.attached_tool = card
            c.tool_receiver = target
        await self._fire_triggered_abilities(
            player_id, target, Triggers.ON_TOOL_ATTACHED, ctx_setup=_tool_setup)

    async def _execute_use_ability(self, player_id, card, entry) -> bool:
        """Activates a Pokemon's usable ability (once-per-turn / VSTAR).
        Returns True when the ability ends the turn (Ability.ends_turn)."""
        action_id = entry["selectableAction"]["actionID"]
        ability = ABILITIES_BY_ID.get(action_id)
        if ability is None:
            logging.warning(
                f"[Session {self.game_id}] Ability {action_id} on "
                f"{card.entity_id} has no registered definition; ignoring."
            )
            return False
        if ability.activation != Activations.UNLIMITED:
            self.turn_state.used_abilities.add((card.entity_id, action_id))
        if ability.shared_once_per_turn:
            self.turn_state.used_named_abilities.add(ability.shared_once_per_turn)
        if ability.vstar:
            self.turn_state.vstar_used.add(player_id)
            self._mark_token_spent(player_id, PlayerAttrID.HAS_VSTAR_TOKEN)
        logging.info(
            f"[Session {self.game_id}] {self.players[player_id].screen_name} "
            f"uses ability '{ability.title}'."
        )
        ctx = await resolve_activated_ability(self, player_id, card, ability)
        return ctx is not None and ctx.ends_turn

    def _take_pending_turn_end(self) -> bool:
        """Whether an effect that ran inside the last action asked for the
        turn to end (a Mega Evolution arriving); reading it clears it."""
        pending = getattr(self, "_pending_turn_end", False)
        self._pending_turn_end = False
        return pending

    async def _execute_evolve(self, player_id, card, entry, target_ids):
        """Evolves the target: the evolution takes its slot, the old stack tucks underneath."""
        target_id = self._validated_target(entry, target_ids)
        target = self.board_state.get_entity(target_id) if target_id else None
        if not target or not target.parent:
            logging.warning(
                f"[Session {self.game_id}] Evolve without a valid target "
                f"({target_ids}); re-offering."
            )
            return
        # "When you play <card> from your hand to evolve this Pokemon, before
        # it evolves" (Kinesis): the Pokemon being evolved goes first.
        def _setup(c, _card=card):
            c.evolution_card = _card
        await self._fire_triggered_abilities(
            player_id, target, Triggers.ON_BEING_EVOLVED, ctx_setup=_setup)
        if card.parent is None or target.parent is None                 or target._containing_area_name() not in ("activePokemonArea", "bench"):
            return
        await self.perform_evolution(player_id, card, target)

    async def perform_evolution(self, player_id, evolution_card, target,
                                from_zone_intro: bool = False) -> bool:
        """State + bracket core of an evolution (shared by the play executor
        and effect-driven evolution, which bypasses the may-evolve rules).

        from_zone_intro sends the evolution card's intro to the OWNER too
        (hidden-zone sources like the deck; the wrap-FX rule needs the card's
        attrs applied before the Evolve bracket on both viewers).
        """
        card = evolution_card
        area = target.parent if target is not None else None
        if not target or not area:
            return False
        # A LEGEND neither evolves nor is evolved into; a half is not a card
        # that evolves anything.
        if isinstance(card, (CompositePartEntity, CompositePokemonEntity)) \
                or isinstance(target, CompositePokemonEntity):
            return False
        # Evolving puts the evolution card into play: Eternal Zone refuses a
        # non-Darkness one however the evolution is driven (hand play, Rare
        # Candy, an Ability).
        owner = target.owning_player_id or player_id
        if putting_into_play_blocked(self.board_state, owner, card):
            logging.info(
                f"[Session {self.game_id}] {card.entity_id} may not be put into "
                f"play (Eternal Zone); evolution refused."
            )
            return False

        slot = self.board_state.bench_slot_of(target)
        # Muk's Poison Sack: asked before the evolution card is in play, and
        # again after (its own Ability -- Galarian Weezing's Neutralizing Gas
        # -- may have switched Poison Sack off by then).
        poisoned_name = CLIENT_SPECIAL_CONDITION_NAMES[SpecialConditions.POISONED]
        was_poisoned = poisoned_name in (target.get_attribute(AttrID.SPECIAL_CONDITIONS) or [])
        poison_count = self.poison_counters.get(target.entity_id, 1)
        hold_before = poison_evolution_hold(self.board_state, target) if was_poisoned else None

        # Damage counters carry through evolution: capture what the
        # pre-evolution had taken (before attachments move off it) so it can be
        # transferred onto the evolution card, which otherwise enters at full HP.
        damage_taken = max(
            0, effective_max_hp(self.board_state, target) - target.get_attribute(AttrID.HP, 0)
        )

        # A BREAK Evolution wears its previous Evolution's Weakness,
        # Resistance and Retreat Cost; set before the intro so both viewers
        # see them on the card as it lands.
        if card.get_attribute(AttrID.STAGE) == PokemonStage.BREAK.value:
            for attr in self._BREAK_RETAINED_ATTRS:
                # Remember the BREAK's own printed value once, so leaving
                # play can hand the borrowed stats back.
                card.attribute_originals.setdefault(attr.value, card.get_attribute(attr))
                card.set_attribute(attr, target.get_attribute(attr))

        moves = []
        if not self.board_state.move_card(card.entity_id, area.entity_id, slot):
            return False
        moves.append(self._entity_moved_msg(card.entity_id, area.entity_id, slot))

        # Re-nest pre-existing attachments, then the pre-evolution card itself.
        for attachment in list(target.children):
            position = len(card.children)
            self.board_state.attach_card(attachment.entity_id, card.entity_id)
            moves.append(self._entity_moved_msg(attachment.entity_id, card.entity_id, position))
        position = len(card.children)
        self.board_state.attach_card(target.entity_id, card.entity_id)
        moves.append(self._entity_moved_msg(target.entity_id, card.entity_id, position))

        # The counters now live on the evolution; clear the tucked-under
        # pre-evolution's HP so its stale damage isn't re-rendered on inspect.
        self.reset_pokemon_damage(target)
        if damage_taken:
            card.set_attribute(
                AttrID.HP,
                max(0, effective_max_hp(self.board_state, card) - damage_taken),
            )

        # The Evolve executor (M.k) plays the spin FX itself; its ctor requires
        # the "From"/"Into" data effects and crashes without them.
        data_effects = [
            self._entity_id_data_effect_msg("From", target.entity_id),
            self._entity_id_data_effect_msg("Into", card.entity_id),
        ]
        if from_zone_intro:
            # Deck-sourced evolution: the owner is blind too, so their intro
            # rides its own SerialSequence bracket before the Evolve bracket.
            owner_viewer = self.players.get(player_id)
            if owner_viewer is not None:
                await self.send_game_sequence(
                    [owner_viewer], GameSequence.SERIAL_SEQUENCE,
                    [self._entity_introduced_msg(card)],
                )
        await self._send_play_sequence(
            player_id, GameSequence.EVOLVE, data_effects + moves, [card]
        )

        # Push the transferred damage so the evolution renders its HP tracker,
        # and the tucked pre-evolution's reset so its stale damage never
        # re-renders (e.g. in the discard pile after a later knockout).
        if damage_taken:
            for entity in (card, target):
                envelope = self._sequence_envelope(
                    EMPTY_SEQUENCE_ID, self._hp_attribute_msg(entity)
                )
                await self.broadcast_packet(OutboundMsg.SEQUENCE_MESSAGE.value, envelope)

        # Freshly entered play: cannot evolve again this turn.
        self.turn_state.mark_entered_play(card.entity_id)
        logging.info(
            f"[Session {self.game_id}] {self.players[player_id].screen_name} "
            f"evolved {target.entity_id} into {card.entity_id}."
        )

        # Sea of Nothingness: every Special Condition stays through the
        # evolution, Poison included (no Poison Sack choice to make).
        keep_all = bool(target.get_attribute(AttrID.SPECIAL_CONDITIONS))             and conditions_survive_evolution(self.board_state, card)
        snapshot = self._condition_snapshot(target) if keep_all else None
        # Dizzying Valley: a Confused Pokemon stays Confused through the
        # evolution (asked before the wipe, of the new top card).
        keep_confused = not keep_all and (
            CLIENT_SPECIAL_CONDITION_NAMES[SpecialConditions.CONFUSED]
            in (target.get_attribute(AttrID.SPECIAL_CONDITIONS) or [])
            and confusion_survives_evolution(self.board_state, card))
        hold_after = poison_evolution_hold(self.board_state, card) if was_poisoned else None
        keep_poison = hold_after == "keep"
        if keep_all:
            was_poisoned = keep_poison = False
        if was_poisoned and (keep_poison != (hold_before == "keep")
                             or "optional" in (hold_before, hold_after)):
            # The evolution card's Ability and Poison Sack apply at the same
            # moment (Neutralizing Gas evolving onto a Poisoned Koffing), or
            # the Pokemon is shielded from the opponent's Abilities (Luminous
            # Wing): the evolving Pokemon's owner chooses whether the Poison
            # is recovered from.
            ask = EffectContext(self, player_id, None, None)
            index = await ask.present_card_choice(
                card, "Poison", ["Recover from Poison", "Stay Poisoned"],
                player_id=player_id)
            keep_poison = index == 1
        # needs live client verification: condition marker clears on evolve
        if self.clear_pokemon_effects(target):
            await self.send_game_sequence(
                list(self.players.values()), GameSequence.REMOVE_SPECIAL_CONDITION,
                [self._entity_id_data_effect_msg("Target", target.entity_id),
                 self._condition_attr_msg(target)],
            )
        if keep_all:
            await self._carry_conditions(card, snapshot)
        if keep_confused:
            await self._carry_confusion(card)
        if keep_poison:
            await self._carry_poison(card, poison_count)

        # Wyndon Stadium: heal a Pokemon just evolved from hand (deck-sourced
        # evolutions ride from_zone_intro and are not "played from hand").
        if not from_zone_intro:
            heal = evolve_heal_amount(self.board_state, card, target, player_id)
            if heal > 0:
                heal_ctx = EffectContext(self, player_id, card, None)
                if await heal_ctx.heal(heal, target=card):
                    await self._flush_effect_runs(heal_ctx)

        # The trigger ctx says where the evolution card came from, for the
        # "when you play this Pokemon from your hand to evolve" wording
        # (Sparkling Ripples): a Wally/Rare Candy-from-deck evolution rides
        # from_zone_intro and is not a hand play.
        # The Stadium's watch (Po Town's damage counters) goes off at the same
        # moment: the evolving Pokemon's owner orders the ones that declare
        # trigger_applies (Lycanroc-GX's Bloodthirsty Eyes -- with Shadow Box
        # in play, Po Town first leaves it damaged and without Abilities).
        def _evolve_setup(c):
            c.evolved_from_hand = not from_zone_intro
            c.evolving_player_id = player_id
            c.evolved_pokemon = card
        entries = [(player_id, card, a) for a in self._abilities_of(card)
                   if a.has_trigger(Triggers.ON_EVOLVE)]
        stadium_area = self.board_state.find_global_area("activeStadium")
        for stadium in list(stadium_area.children if stadium_area else []):
            entries.extend((player_id, stadium, a) for a in self._abilities_of(stadium)
                           if a.has_trigger(Triggers.ON_POKEMON_EVOLVED))
        # In-play Pokemon watching every evolution (Team Rocket's Ampharos's
        # Darkest Impulse) ride the same watch.
        for watcher_pid in self.board_state.player_ids:
            for watcher in list(self.board_state.pokemon_in_play(watcher_pid)):
                if watcher is card:
                    continue
                entries.extend((watcher_pid, watcher, a) for a in self._abilities_of(watcher)
                               if a.has_trigger(Triggers.ON_POKEMON_EVOLVED))
        await self._run_simultaneous_triggers(entries, _evolve_setup, player_id,
                                              shown_card=card)
        # Mega Evolution rule: "When 1 of your Pokemon becomes a Mega Evolution
        # Pokemon, your turn ends." However it got there -- from the hand, or
        # through Wally -- the action that brought it ends the turn once it
        # has finished resolving.
        if mega_evolution_ends_turn(self.board_state, card):
            self._pending_turn_end = True
        # Hand-played evolutions also fire the owner's OTHER Pokemon (Eevee's
        # Resonant Evolution); deck-sourced ones aren't "played from hand".
        if not from_zone_intro:
            await self._fire_ally_evolved_triggers(player_id, card, target)
        # Rebroadcast printed + tool-granted abilities so the client panel
        # isn't left on the pre-evolution's attacks (Trade the turn you evolve).
        await self.refresh_granted_abilities(card)
        # Tucking the pre-evolution can switch off a capacity-raising ability.
        await self.enforce_bench_capacity()
        return True

    async def perform_devolution(self, pokemon, destination_name: str = "hand",
                                 clamp_nonlethal: bool = False):
        """One devolution step: the top evolution card leaves the stack and
        the previous stage takes its place, carrying the damage.

        Devolve bracket (IL-verified, executor d.o): data effects From=<removed
        evolution card> / Into=<remaining stage>, ALL moves pre-handled (the
        executor plays the spin + DevolutionLeft/Right flights itself and
        auto-flies Into toward the KO pile when its HP tracker hits 0 -- so a
        non-final step clamps the sent HP above lethal via clamp_nonlethal).
        Returns (promoted_stage, removed_card) or None.
        """
        area = pokemon.parent
        owner_id = pokemon.owning_player_id
        if area is None or owner_id is None:
            return None
        evolves_from = pokemon.get_attribute(AttrID.EVOLUTION_LOGIC_FROM)
        prev = next(
            (c for c in pokemon.children
             if is_stacked_pokemon(c)
             and c.get_attribute(AttrID.EVOLUTION_LOGIC_NAME) == evolves_from),
            None,
        )
        dest = self.board_state.find_player_area(owner_id, destination_name)
        if prev is None or dest is None:
            return None
        damage_taken = max(
            0, effective_max_hp(self.board_state, pokemon)
            - pokemon.get_attribute(AttrID.HP, 0)
        )
        slot = self.board_state.bench_slot_of(pokemon)

        moves = []
        # The previous stage takes the board spot...
        self.board_state.move_card(prev.entity_id, area.entity_id)
        moves.append(self._entity_moved_msg(prev.entity_id, area.entity_id, slot))
        # ...inherits the attachments and any older stages...
        for other in [c for c in list(pokemon.children)]:
            position = len(prev.children)
            self.board_state.attach_card(other.entity_id, prev.entity_id)
            moves.append(self._entity_moved_msg(other.entity_id, prev.entity_id, position))
        # ...and the removed evolution card goes to the hand/deck.
        position = len(dest.children)
        self.board_state.move_card(pokemon.entity_id, dest.entity_id)
        moves.append(self._entity_moved_msg(pokemon.entity_id, dest.entity_id, position))

        # "(That Pokemon can't evolve this turn.)" -- every card that
        # devolves prints it, so it belongs here rather than on each of them.
        self.turn_state.devolved_this_turn.add(prev.entity_id)
        # Devolving removes Special Conditions (not damage); the removed card
        # leaves play as a fresh card. Dizzying Valley keeps Confusion; Sea
        # of Nothingness keeps them all.
        keep_all = bool(pokemon.get_attribute(AttrID.SPECIAL_CONDITIONS))             and conditions_survive_evolution(self.board_state, prev)
        snapshot = self._condition_snapshot(pokemon) if keep_all else None
        keep_confused = not keep_all and (
            CLIENT_SPECIAL_CONDITION_NAMES[SpecialConditions.CONFUSED]
            in (pokemon.get_attribute(AttrID.SPECIAL_CONDITIONS) or [])
            and confusion_survives_evolution(self.board_state, prev))
        poisoned_name = CLIENT_SPECIAL_CONDITION_NAMES[SpecialConditions.POISONED]
        hold = (poison_evolution_hold(self.board_state, prev)
                if not keep_all and poisoned_name in (pokemon.get_attribute(AttrID.SPECIAL_CONDITIONS) or [])
                else None)
        keep_poison = hold == "keep"
        if hold == "optional":
            # Shielded from the opponent's Abilities: Poison Sack holds it
            # only if its owner chooses.
            owner = prev.owning_player_id
            ask = EffectContext(self, owner, None, None)
            index = await ask.present_card_choice(
                prev, "Poison", ["Recover from Poison", "Stay Poisoned"], player_id=owner)
            keep_poison = index == 1
        poison_count = self.poison_counters.get(pokemon.entity_id, 1)
        self.clear_pokemon_effects(pokemon)
        self.reset_pokemon_damage(pokemon)
        self.reset_ability_usage(pokemon)
        prev_max = effective_max_hp(self.board_state, prev)
        prev_hp = max(0, prev_max - damage_taken)
        prev.set_attribute(AttrID.HP, prev_hp)
        # Clamp only the SENT value on non-final steps: the executor flies
        # Into toward the KO pile the moment its HP tracker reads 0.
        sent_hp = max(10, prev_hp) if clamp_nonlethal else prev_hp

        data_effects = [
            self._entity_id_data_effect_msg("From", pokemon.entity_id),
            self._entity_id_data_effect_msg("Into", prev.entity_id),
        ]
        attrs = [
            self._build_msg(
                OutboundMsg.ATTRIBUTE_MODIFIED.value,
                {
                    "gameID": self.game_id,
                    "entityID": prev.entity_id,
                    "attribute": {
                        "name": AttrID.HP.value,
                        "value": sent_hp,
                        "originalValue": prev_max,
                        "modValue": None,
                    },
                },
            ),
            self._hp_attribute_msg(pokemon),
        ]
        attrs.extend(self._clear_departed_visualizations(pokemon))
        await self.send_game_sequence(
            list(self.players.values()), GameSequence.DEVOLVE,
            data_effects + moves + attrs,
        )
        if keep_all:
            await self._carry_conditions(prev, snapshot)
        if keep_confused:
            await self._carry_confusion(prev)
        if keep_poison:
            await self._carry_poison(prev, poison_count)
        await self.refresh_granted_abilities(prev)
        logging.info(
            f"[Session {self.game_id}] {pokemon.entity_id} devolved into "
            f"{prev.entity_id} ({destination_name})."
        )
        return prev, pokemon

    def transfer_pokemon_state(self, old, new) -> List[str]:
        """Rekeys every per-entity effect (Special Conditions, locks, turn
        stamps, temporary passives) from `old` onto `new` for identity swaps
        ("any other effects remain on the new Pokemon"). Once-per-turn ability
        usage stays behind: the swapped-in card is a different Pokemon.
        Returns the transferred conditions array."""
        conditions = list(old.get_attribute(AttrID.SPECIAL_CONDITIONS) or [])
        new.set_attribute(AttrID.SPECIAL_CONDITIONS, conditions)
        old.set_attribute(AttrID.SPECIAL_CONDITIONS, [])
        old_id, new_id = old.entity_id, new.entity_id
        ts = self.turn_state
        # The incoming entity may carry stale keys from an earlier stint in
        # play: its old entries are dropped even when `old` has none to move.
        for entity_map in (self.sleep_checkup_coins, self.poison_counters,
                           self.paralyzed_since, ts.entered_play_turn,
                           ts.became_active_turn, ts.retreat_locks,
                           ts.attach_restrictions, ts.attack_flip_checks,
                           ts.damage_taken, ts.damage_taken_last_turn):
            entity_map.pop(new_id, None)
            if old_id in entity_map:
                entity_map[new_id] = entity_map.pop(old_id)
        for entity_set in (ts.retreated_entities, ts.healed_entities,
                           ts.ignore_target_effects_entities,
                           ts.on_move_to_active_fired):
            entity_set.discard(new_id)
            if old_id in entity_set:
                entity_set.discard(old_id)
                entity_set.add(new_id)
        for key in [k for k in ts.attack_locks if k[0] == old_id]:
            ts.attack_locks[(new_id, key[1])] = ts.attack_locks.pop(key)
        ts.attack_effects = [
            (name, (new_id, key[1]) if name == "attack_locks" and key[0] == old_id
             else key)
            for name, key in ts.attack_effects]
        for temp in self.board_state.temporary_passives:
            if temp.carrier_entity_id == old_id:
                temp.carrier_entity_id = new_id
        return conditions

    async def perform_identity_swap(self, outgoing, incoming,
                                    destination_name: str = "discard",
                                    transfer: bool = True,
                                    ctx=None):
        """Switches an in-play Pokemon with a card from the owner's hand or
        discard: `incoming` takes the exact board spot (Active or the same
        bench slot) and `outgoing` goes to `destination_name`.

        transfer=True carries attachments, damage, Special Conditions and
        turn stamps onto the new Pokemon (Stance Change / V Transformation /
        Thorton); transfer=False sends the attachments to the destination
        pile with the outgoing card and the new Pokemon enters fresh
        (Phantom Transformation). With ctx the choreography is QUEUED on it
        (so the ability announce/orb bracket plays first) instead of sent.
        Returns `incoming`, or None on failure.
        """
        if isinstance(outgoing, CompositePokemonEntity) \
                or isinstance(incoming, (CompositePartEntity, CompositePokemonEntity)):
            return None
        area = outgoing.parent
        owner_id = outgoing.owning_player_id
        if area is None or owner_id is None or incoming is None \
                or incoming is outgoing:
            return None
        source_area = incoming._containing_area_name()
        dest = self.board_state.find_player_area(owner_id, destination_name)
        out_of_play = self.board_state.find_global_area("outOfPlay")
        if dest is None or out_of_play is None or source_area is None:
            return None
        slot = self.board_state.bench_slot_of(outgoing)
        damage_taken = max(
            0, effective_max_hp(self.board_state, outgoing)
            - outgoing.get_attribute(AttrID.HP, 0)
        ) if transfer else 0
        from_hidden = incoming.is_hidden_from(self._opponent_id(owner_id))

        # Snapshot the stack before the authoritative surgery. The same list
        # drives the client's visual-only outOfPlay detour below.
        stack_cards = list(outgoing.children)

        # The new Pokemon takes the vacated spot...
        self.board_state.move_card(incoming.entity_id, area.entity_id, slot)
        incoming_move = self._entity_moved_msg(incoming.entity_id, area.entity_id, slot)
        stack_moves = []
        # ...the attachments follow it (or go to the pile with the old card)...
        for other in stack_cards:
            if transfer:
                position = len(incoming.children)
                self.board_state.attach_card(other.entity_id, incoming.entity_id)
                stack_moves.append(self._entity_moved_msg(
                    other.entity_id, incoming.entity_id, position))
            else:
                position = len(dest.children)
                self.board_state.move_card(other.entity_id, dest.entity_id)
                stack_moves.append(self._entity_moved_msg(
                    other.entity_id, dest.entity_id, position))
        # ...and the old card leaves play.
        position = len(dest.children)
        self.board_state.move_card(outgoing.entity_id, dest.entity_id)
        outgoing_move = self._entity_moved_msg(
            outgoing.entity_id, dest.entity_id, position)

        conditions: List[str] = []
        if transfer:
            conditions = self.transfer_pokemon_state(outgoing, incoming)
            new_max = effective_max_hp(self.board_state, incoming)
            incoming.set_attribute(AttrID.HP, max(0, new_max - damage_taken))
        else:
            self.clear_pokemon_effects(outgoing)
            self.turn_state.mark_entered_play(incoming.entity_id)
        self.reset_pokemon_damage(outgoing)
        self.reset_ability_usage(outgoing)

        attrs = [self._hp_attribute_msg(incoming), self._hp_attribute_msg(outgoing)]
        for departed in [outgoing] + stack_cards:
            attrs.extend(self._clear_departed_visualizations(departed))
        # Wrap-FX rule: the moving card's intro rides a preceding SerialSequence.
        runs = [(GameSequence.SERIAL_SEQUENCE,
                 [self._entity_introduced_msg(incoming)])]
        if from_hidden:
            # Standalone Return:true reveal: m.u presents the card large and
            # clears it home itself, so the TransformSwap shine does the swap.
            runs.append((GameSequence.GROUPED_MOVE,
                         [self._reveal_card_msg(incoming.entity_id, True)]))
            
        parking_position = len(out_of_play.children)
        parking_moves = []
        for parked in [incoming] + stack_cards + [outgoing]:
            parking_moves.append(self._entity_moved_msg(
                parked.entity_id,
                out_of_play.entity_id,
                parking_position,
                stamp_slot=False,
            ))
            parking_position += 1
        runs.append((GameSequence.TRANSFORM_SWAP,
                     [self._entity_id_data_effect_msg("From", outgoing.entity_id),
                      self._entity_id_data_effect_msg("Into", incoming.entity_id),
                      NestedSequence(GameSequence.ROBO_SUBSTITUTE,
                                     parking_moves)] + attrs))
        runs.append((GameSequence.ROBO_SUBSTITUTE,
                     stack_moves + [outgoing_move, incoming_move]))
        if conditions:
            # Executor ctor (M.u) requires the "Target" data effect first.
            runs.append((GameSequence.ADD_SPECIAL_CONDITION,
                         [self._entity_id_data_effect_msg("Target", incoming.entity_id),
                          self._condition_attr_msg(incoming)]))
        if ctx is not None:
            for bracket, msgs in runs:
                for msg in msgs:
                    ctx._queue(msg, bracket=bracket.value)
            ctx.deferred_actions.append(
                lambda p=incoming: self.refresh_granted_abilities(p))
        else:
            players = list(self.players.values())
            for bracket, msgs in runs:
                await self.send_game_sequence(players, bracket, msgs)
            await self.refresh_granted_abilities(incoming)
        logging.info(
            f"[Session {self.game_id}] {outgoing.entity_id} identity-swapped "
            f"with {incoming.entity_id} (out to {destination_name})."
        )
        return incoming

    async def _trainer_use_flip(self, player_id: str, card) -> bool:
        """Quaking Fist: while a trainer flip check is on `player_id`, each
        Trainer card they try to use from hand needs heads; tails discards
        it unused (it never counts as played). Returns True to proceed."""
        title = self.turn_state.trainer_flip_check(player_id)
        if title is None or card._containing_area_name() != "hand":
            return True
        flip = random.choice([0, 1])
        if coin_flips_forced_tails(self.board_state, player_id):
            flip = 1
        heads = flip == 0
        self.stat_add(player_id, "headsflipped", 1 if heads else 0)
        self.stat_add(player_id, "tailsflipped", 0 if heads else 1)
        await self.send_game_sequence(
            list(self.players.values()), GameSequence.POKE_ABILITY,
            [self._build_msg(
                OutboundMsg.MULTIPLE_COIN_FLIP_WITH_CONTEXT_EFFECT.value,
                {
                    "gameID": self.game_id,
                    "resultLst": [flip],
                    "title": {"id": title or TEXT_ATTACK_FLIP_CHECK},
                    "gameText": {"id": TEXT_ATTACK_FLIP_PROCEEDS if heads
                                 else TEXT_ATTACK_FLIP_FAILS},
                    "source": card.entity_id,
                    "targets": [card.entity_id],
                },
            )],
        )
        await self.choreo_pause(2.0)
        if heads:
            return True
        discard_area = self.board_state.find_player_area(
            player_id, discard_area_name(card.archetype_id))
        if discard_area is not None:
            position = len(discard_area.children)
            if self.board_state.move_card(card.entity_id, discard_area.entity_id):
                card.owning_player_id = player_id
                opponent = self.players.get(self._opponent_id(player_id))
                if opponent is not None:
                    await self.send_game_sequence(
                        [opponent], GameSequence.SERIAL_SEQUENCE,
                        [self._entity_introduced_msg(card)])
                await self.send_game_sequence(
                    list(self.players.values()), GameSequence.GROUPED_MOVE,
                    [self._entity_moved_msg(card.entity_id, discard_area.entity_id, position)])
        logging.info(
            f"[Session {self.game_id}] {self.players[player_id].screen_name}'s "
            f"trainer {card.entity_id} was discarded by a failed flip."
        )
        return False

    async def _execute_play_trainer(self, player_id, card, play_target=None) -> bool:
        """Plays an Item/Supporter: revealed onto activeTrainer, effect resolves,
        then discarded. Returns True when the effect ended the turn (Rotom Bike)."""
        trainer_area = self.board_state.find_global_area("activeTrainer")
        discard_area = self.board_state.find_player_area(player_id, "discard")
        if not trainer_area or not discard_area:
            return False
        if not await self._trainer_use_flip(player_id, card):
            return False
        if not self.board_state.move_card(card.entity_id, trainer_area.entity_id):
            return False
        card.owning_player_id = player_id  # global area move clears the owner
        if card.get_attribute(AttrID.TRAINER_TYPE) == TrainerType.SUPPORTER.value:
            self.turn_state.supporter_played = True
            self.turn_state.supporter_plays += 1
        self._record_trainer_played(card)
        self.stat_add(player_id, "trainersplayed")

        # Stale attack sources make k.z skip the reveal suppression
        # (isRevealDuringAttack) and double-present the card.
        await self._broadcast_attack_sources([])

        # Placement: owner gets TrainerCard (l.c instant-confirms the local
        # drag); non-owners get PlayCard — TrainerCard's l.c wrap hides the
        # ->activeTrainer move from k.z's reveal scan, and only a plain move
        # lets the delegation present the card large before it flies into
        # the slot, where it sits while the effect resolves.
        place = self._entity_moved_msg(card.entity_id, trainer_area.entity_id, 0)
        intros = [self._entity_introduced_msg(card)]
        reveal = self._reveal_card_msg(card.entity_id, True)
        for pid, viewer in self.players.items():
            if pid == player_id:
                await self.send_game_sequence([viewer], GameSequence.TRAINER_CARD, [place])
            else:
                await self.send_game_sequence([viewer], GameSequence.SERIAL_SEQUENCE, intros)
                await self.send_game_sequence([viewer], GameSequence.PLAY_CARD, [reveal, place])

        # Effect dialogs run after placement so both viewers see the card on
        # the trainer slot while the player decides.
        ctx = await resolve_trainer_effect(self, player_id, card, play_target=play_target)
        logging.info(
            f"[Session {self.game_id}] {self.players[player_id].screen_name} "
            f"played trainer {card.entity_id}."
        )

        if ctx is not None:
            # Effect messages flush as bracket runs; draws carry their own
            # Draw brackets (m.c plays the staggered card-draw fan), anything
            # untagged rides a plain GroupedMove.
            await self._flush_effect_runs(ctx)

        # Normally the trainer discards after resolving; skip when the effect
        # relocated it elsewhere (Hisuian Heavy Ball swaps itself into prizes).
        if card.parent is trainer_area:
            # Prism Star rule: a Prism Star Supporter (Lysandre, Lance) goes to
            # the Lost Zone instead of the discard pile.
            discard_area = self.board_state.find_player_area(
                player_id, discard_area_name(card.archetype_id)) or discard_area
            position = len(discard_area.children)
            self.board_state.move_card(card.entity_id, discard_area.entity_id)
            discard = self._entity_moved_msg(card.entity_id, discard_area.entity_id, position)
            await self.send_game_sequence(
                list(self.players.values()), GameSequence.TRAINER_CARD, [discard]
            )
        if ctx is not None:
            await self._settle_effect_knockouts(ctx)
            # Effects that vacated the Active spot (Scoop Up Net) promote after
            # the choreography flushes.
            for hook in ctx.deferred_actions:
                await hook()
            # The effect may have removed a Stadium / toggled capacity passives.
            await self.enforce_bench_capacity()
        return ctx is not None and ctx.ends_turn

    def _record_trainer_played(self, card):
        """Stamps the trainer into this turn's history ledger."""
        name = card.get_attribute(AttrID.NAME)
        name = name.get("id", "") if isinstance(name, dict) else (name or "")
        display = getattr(def_for(card.archetype_id), "display_name", None) or name
        self.turn_state.trainers_played.append(
            (card.archetype_id, display, card.get_attribute(AttrID.TRAINER_TYPE))
        )

    async def _execute_play_stadium(self, player_id, card):
        """Plays a Stadium: the previous one goes to its owner's discard.

        Dual Stadiums (Legendary Ocean Trench) also pull their companion
        printing from hand and land both halves in collector-number order.
        """
        stadium_area = self.board_state.find_global_area("activeStadium")
        if not stadium_area:
            return
        definition = def_for(card.archetype_id)
        companion_fn = getattr(definition, "companion", None)
        partner = companion_fn(self.board_state, player_id, card) if companion_fn else None
        if companion_fn is not None and partner is None:
            return
        if not await self._trainer_use_flip(player_id, card):
            return
        incoming = [card]
        if partner is not None:
            incoming.append(partner)
        incoming.sort(
            key=lambda c: getattr(def_for(c.archetype_id), "collector_number", 0) or 0
        )
        # Chaotic Swell: the Stadium replacing it is discarded right after it
        # and never gets its effect. Read before the swap, while it is still
        # the one in play.
        swept_away = any(
            getattr(def_for(existing.archetype_id), "discards_replacement", False)
            for existing in stadium_area.children
        )
        # The replaced Stadium leaves AFTER the new one lands (Spirit PR #12):
        # a StadiumPresent bracket carrying both moves flashed the new card
        # back to the hand and clipped it into the playmat, so the play is
        # an ordinary PlayCard and the old card's exit a GroupedMove after.
        replaced = list(stadium_area.children)
        moves = []
        for stadium_card in incoming:
            position = len(stadium_area.children)
            if not self.board_state.move_card(stadium_card.entity_id, stadium_area.entity_id):
                return
            # Keep the owner so the next stadium can route this one to the right discard.
            stadium_card.owning_player_id = player_id
            moves.append(self._entity_moved_msg(
                stadium_card.entity_id, stadium_area.entity_id, position
            ))
        # Spend the turn's one Stadium play. Before the Chaotic Swell branch
        # below returns, so a swept Stadium still counts as played.
        self.turn_state.stadium_played = True
        self._record_trainer_played(card)
        self.stat_add(player_id, "trainersplayed")
        logging.info(
            f"[Session {self.game_id}] {self.players[player_id].screen_name} "
            f"played stadium {card.entity_id}."
        )
        await self._send_play_sequence(
            player_id, GameSequence.PLAY_CARD, moves, incoming
        )
        exits = []
        for existing in replaced:
            owner_id = existing.owning_player_id or player_id
            # Prism Star Stadiums (Thunder Mountain) are Lost-Zoned, not
            # discarded, when the next Stadium replaces them.
            owner_pile = self.board_state.find_player_area(
                owner_id, discard_area_name(existing.archetype_id))
            if owner_pile:
                position = len(owner_pile.children)
                self.board_state.move_card(existing.entity_id, owner_pile.entity_id)
                exits.append(self._entity_moved_msg(
                    existing.entity_id, owner_pile.entity_id, position
                ))
        if exits:
            await self._send_play_sequence(
                player_id, GameSequence.GROUPED_MOVE, exits, []
            )

        if swept_away:
            # It came into play and is discarded straight away, which is what
            # the card says and what the animation shows; skipping the effect
            # below is the "(The new Stadium card has no effect.)" half.
            sweep = []
            for stadium_card in incoming:
                pile = self.board_state.find_player_area(
                    player_id, discard_area_name(stadium_card.archetype_id))
                if not pile:
                    continue
                position = len(pile.children)
                self.board_state.move_card(stadium_card.entity_id, pile.entity_id)
                sweep.append(self._entity_moved_msg(
                    stadium_card.entity_id, pile.entity_id, position))
            if sweep:
                await self.send_game_sequence(
                    list(self.players.values()),
                    GameSequence.SERIAL_SEQUENCE, sweep)
            await self.enforce_bench_capacity()
            return

        # A Stadium's own `effect` runs once, here: after the card is on the
        # board (so both viewers see it while the player answers a dialog) and
        # before the bench shrink, which a come-into-play effect may change
        # (Parallel City picks which side gets the 3-Bench half). Fires for the
        # card the player actually played -- a dual Stadium is one play, not
        # two, and `incoming` is collector-number sorted, not click order.
        # resolve_trainer_effect returns None for the 79 Stadiums that script
        # no effect, so this is inert for all of them. Unlike a Trainer, the
        # card stays in play afterwards; nothing discards it here.
        ctx = await resolve_trainer_effect(self, player_id, card)
        if ctx is not None:
            await self._flush_effect_runs(ctx)
            await self._settle_effect_knockouts(ctx)
            for hook in ctx.deferred_actions:
                await hook()

        # A capacity-reducing Stadium (Collapsed Stadium) shrinks benches now.
        await self.enforce_bench_capacity()

    async def _execute_retreat(self, player_id, card, entry, target_ids):
        """Retreats the Active: pays the cost to discard, swaps with a benched Pokemon."""
        bench_area = self.board_state.find_player_area(player_id, "bench")
        active_area = self.board_state.find_player_area(player_id, "activePokemonArea")
        discard_area = self.board_state.find_player_area(player_id, "discard")
        if not bench_area or not active_area or not discard_area:
            return

        valid_by_kind = {
            info.get("name"): set(info.get("validTargets") or [])
            for info in (entry.get("targetInfoLst") or [])
        }
        cost_valid = valid_by_kind.get(SelectionKind.RETREAT_COST_ENTITY_LIST.value, set())
        new_active_valid = valid_by_kind.get(SelectionKind.RETREAT_NEW_ACTIVE.value, set())
        discard_ids = [t for t in target_ids if t in cost_valid]
        new_active_id = next((t for t in target_ids if t in new_active_valid), None)
        new_active = self.board_state.get_entity(new_active_id) if new_active_id else None
        if new_active is None or new_active.parent is not bench_area:
            logging.warning(
                f"[Session {self.game_id}] Retreat without a valid new Active "
                f"({target_ids}); re-offering."
            )
            return

        cost = effective_retreat_cost(self.board_state, card)
        energies = [
            e for e in (self.board_state.get_entity(eid) for eid in discard_ids)
            if isinstance(e, EnergyEntity) or getattr(e, "acts_as_energy", False)
        ]
        paid = sum(energy_provided_count(e, self.board_state) for e in energies)
        if paid < cost:
            logging.warning(
                f"[Session {self.game_id}] Retreat cost {cost} underpaid "
                f"({paid}) by {discard_ids}; re-offering."
            )
            return

        # Slimy Sliding (Goodra): the retreating side flips first; tails
        # pays nothing and switches nothing, but the retreat is spent.
        slide = retreat_flip_title(self.board_state, card)
        if slide:
            flip = random.choice([0, 1])
            if coin_flips_forced_tails(self.board_state, player_id):
                flip = 1
            await self.send_game_sequence(
                list(self.players.values()), GameSequence.POKE_ABILITY,
                [self._build_msg(
                    OutboundMsg.MULTIPLE_COIN_FLIP_WITH_CONTEXT_EFFECT.value,
                    {"gameID": self.game_id, "resultLst": [flip], "title": {"id": slide},
                     "source": card.entity_id, "targets": [card.entity_id]},
                )],
            )
            if flip == 1:
                self.turn_state.retreated = True
                return

        # The Retreat executor (N.P) requires the Retreating/NewActive data
        # effects, applies both Pokemon moves data-only (it plays the swap
        # animations itself), and WrapSequences the energy discards.
        messages = [
            self._entity_id_data_effect_msg("Retreating", card.entity_id),
            self._entity_id_data_effect_msg("NewActive", new_active.entity_id),
        ]
        for eid in discard_ids:
            # A passive may redirect a retreat-cost energy (Skaters' Park
            # returns basic Energy to "hand") instead of the discard pile;
            # otherwise the card's own discard-from-play destination applies
            # (Recycle Energy: "put it into your hand instead").
            energy = self.board_state.get_entity(eid)
            dest_area = discard_area
            dest_name = (retreat_energy_destination(self.board_state, card, energy)
                         or discard_destination_for(self.board_state, energy)) \
                if energy is not None else None
            if dest_name:
                dest_area = self.board_state.find_player_area(
                    player_id, dest_name) or discard_area
            position = len(dest_area.children)
            if self.board_state.move_card(eid, dest_area.entity_id):
                messages.append(self._entity_moved_msg(eid, dest_area.entity_id, position))
        # The old active takes the new active's rendered SLOT (client stamp),
        # captured before the active move overwrites new_active's stamp with 0.
        slot = self.board_state.bench_slot_of(new_active)
        self.board_state.move_card(new_active.entity_id, active_area.entity_id)
        messages.append(self._entity_moved_msg(new_active.entity_id, active_area.entity_id, 0))
        self.board_state.move_card(card.entity_id, bench_area.entity_id, slot)
        messages.append(self._entity_moved_msg(card.entity_id, bench_area.entity_id, slot))

        self.turn_state.retreated = True
        logging.info(
            f"[Session {self.game_id}] {self.players[player_id].screen_name} "
            f"retreated {card.entity_id} for {new_active.entity_id} "
            f"(discarded {len(discard_ids)} energy)."
        )
        await self.send_game_sequence(
            list(self.players.values()), GameSequence.RETREAT, messages
        )

        # All effects (Special Conditions, attack locks) end when a Pokemon
        # leaves the Active spot; a separate follow-up bracket is the safe
        # pattern here (the Retreat executor's non-move handling is unverified).
        if self.clear_pokemon_effects(card):
            await self.send_game_sequence(
                list(self.players.values()), GameSequence.REMOVE_SPECIAL_CONDITION,
                [self._entity_id_data_effect_msg("Target", card.entity_id),
                 self._condition_attr_msg(card)],
            )
        # History stamps AFTER the effect clear (it prunes entity-keyed maps).
        self.turn_state.retreated_entities.add(card.entity_id)
        self.turn_state.became_active_turn[new_active.entity_id] = \
            self.turn_state.turn_number
        await self._apply_active_to_bench_counters(player_id, card)
        await self.fire_move_to_active_triggers(new_active)
        await self.fire_move_to_bench_triggers(card)
        await self.fire_opponent_retreat_triggers(player_id, card, new_active)
        # An Active-spot change can flip suppression passives (Tool Jammer).
        await self.resync_effective_max_hp()

    async def _apply_active_to_bench_counters(self, player_id, pokemon):
        """Spikemuth: counters on an Active that moved to its owner's Bench
        during their turn (the retreat path; effects ride switch_active)."""
        counters = active_to_bench_counters(self.board_state, pokemon)
        if counters <= 0 or pokemon.parent is None:
            return
        ctx = EffectContext(self, player_id, pokemon, None)
        await ctx.deal_damage(counters * 10, target=pokemon, as_counters=True)
        await self._flush_effect_runs(ctx)
        if ctx.knockouts:
            await self.resolve_knockouts(ctx)

    async def _execute_attack(self, player_id, card, entry) -> bool:
        """Resolves an attack through the effect engine; attacking ends the turn."""
        action_id = entry["selectableAction"]["actionID"]
        if action_id == borrowed_attacks_action_id(card.entity_id):
            # The Borrowed Attacks stand-in: pick the real attack from the
            # scrollable list, then declare THAT one -- it is this Pokemon's
            # attack in every rules sense (cost paid, locks, "can't use next
            # turn"), not a copy.
            candidates = usable_borrowed_attacks(
                self.board_state, self.turn_state, player_id, card,
                immobilized=_active_immobilized(self.board_state, player_id))
            if not candidates:
                logging.warning(
                    f"[Session {self.game_id}] Borrowed Attacks declared on "
                    f"{card.entity_id} with nothing usable; ignoring."
                )
                return False
            idx = await self.prompt_attack_selection(
                player_id, card, candidates, "Choose an attack to use.")
            if idx is None or not (0 <= idx < len(candidates)):
                return False
            action_id = candidates[idx][1].ability_id
        ability = ABILITIES_BY_ID.get(action_id)
        if ability is None:
            logging.warning(
                f"[Session {self.game_id}] Attack {action_id} on {card.entity_id} "
                f"has no registered definition; resolving with no effect."
            )
        logging.info(
            f"[Session {self.game_id}] {self.players[player_id].screen_name} "
            f"attacks with '{ability.title if ability else action_id}'."
        )
        # Confusion flip FIRST: a failed attack never happened for VSTAR
        # usage or "can't use next turn" locks (compendium ruling).
        conditions = card.get_attribute(AttrID.SPECIAL_CONDITIONS) or []
        if CLIENT_SPECIAL_CONDITION_NAMES[SpecialConditions.CONFUSED] in conditions:
            if not await self._resolve_confusion_flip(player_id, card):
                return True  # tails: the attack fizzles, but the turn still ends

        # Smokescreen-family check, also before any bookkeeping: a cancelled
        # attack never happened for VSTAR usage or attack locks either.
        flip_title = self.turn_state.attack_flip_check(card.entity_id)
        if flip_title is not None:
            if not await self._resolve_attack_attempt_flip(player_id, card, flip_title):
                return True  # tails: the attack does not happen; the turn ends

        if ability is not None:
            if getattr(ability, "locks_next_turn", False):
                self.turn_state.lock_attack(card.entity_id, action_id)
                # Locked by the attack itself: an effect of an attack.
                self.turn_state.attack_effects.append(
                    ("attack_locks", (card.entity_id, action_id)))
            if ability.vstar:
                self.turn_state.vstar_used.add(player_id)
                self._mark_token_spent(player_id, PlayerAttrID.HAS_VSTAR_TOKEN)
            if ability.gx:
                self.turn_state.gx_used.add(player_id)
                self.turn_state.gx_attack_users.add(player_id)
                self._mark_token_spent(player_id, PlayerAttrID.HAS_GX_TOKEN)

        ctx = await resolve_attack(self, player_id, card, ability, action_id)
        # Effects like Aqua Return can remove the attacker itself from play.
        for pid in self._promotion_order(list(self.players.keys())):
            if self.board_state.active_pokemon(pid) is None \
                    and not await self._promote_new_active(pid):
                await self.end_game(
                    self._opponent_id(pid),
                    f"{self.players[pid].screen_name} has no Pokémon left",
                )
        # An attack normally ends the turn; the effect (Additional Order-style
        # ctx flag) or a passive (Fluffy Barrage, evaluated after promotions
        # so "after your opponent chooses a new Active" holds) can keep it.
        keepers = [] if ctx is None else [
            passive
            for passive, carrier in active_passives(self.board_state)
            if passive.attack_keeps_turn(card, ability, ctx, carrier)
        ]
        keeps = ctx is not None and (ctx.attack_keeps_turn or bool(keepers))
        # Festival Lead repeats "an attack it has", so its extra attack does
        # not offer one lent by a Tool or an Energy. An attack that kept its
        # own turn (Additional Order) says nothing of the sort.
        self.turn_state.extra_attack_printed_only = bool(
            keepers
            and not ctx.attack_keeps_turn
            and all(getattr(p, "extra_attack_printed_only", False)
                    for p in keepers)
        )
        if keeps:
            logging.info(
                f"[Session {self.game_id}] Attack kept the turn going for "
                f"{self.players[player_id].screen_name}."
            )
            # Optional second strike (Festival Lead / Fluffy Barrage): ask,
            # then auto-select the attacker so the attack panel opens.
            can_attack_again = any(
                e.get("selectableAction", {}).get("description") == ACTION_USE_ATTACK
                for e in compute_legal_actions(
                    self.board_state, self.turn_state, player_id, self.game_id
                )
            )
            if not can_attack_again:
                return True
            wants_another = await self.prompt_player_choice(
                player_id, PROMPT_ANOTHER_ATTACK, [PROMPT_YES, PROMPT_NO],
            ) == 0
            if not wants_another:
                return True
            self.turn_state.auto_select_attack_entity_id = card.entity_id
            return False
        return True

    async def _resolve_attack_attempt_flip(self, player_id: str, attacker,
                                           title: str) -> bool:
        """Smokescreen-family flip before attacking: tails and the attack does
        not happen (no damage, no lock/VSTAR bookkeeping; the turn still
        ends). PokeAbility bracket: M.s runs the L.x flip with no condition
        pop-in (FlipToWakeUp would stamp the Asleep pop-in)."""
        coins = self.turn_state.attack_flip_coin_count(attacker.entity_id)
        flips = [random.choice([0, 1]) for _ in range(max(1, coins))]
        if coin_flips_forced_tails(self.board_state, player_id):
            flips = [1] * len(flips)  # Contrary: the opponent's in-turn coins are all tails
        heads = all(f == 0 for f in flips)
        self.stat_add(player_id, "headsflipped", sum(1 for f in flips if f == 0))
        self.stat_add(player_id, "tailsflipped", sum(1 for f in flips if f == 1))
        await self.send_game_sequence(
            list(self.players.values()), GameSequence.POKE_ABILITY,
            [self._build_msg(
                OutboundMsg.MULTIPLE_COIN_FLIP_WITH_CONTEXT_EFFECT.value,
                {
                    "gameID": self.game_id,
                    "resultLst": flips,
                    "title": {"id": title or TEXT_ATTACK_FLIP_CHECK},
                    "gameText": {"id": TEXT_ATTACK_FLIP_PROCEEDS if heads
                                 else TEXT_ATTACK_FLIP_FAILS},
                    "source": attacker.entity_id,
                    "targets": [attacker.entity_id],
                },
            )],
        )
        await self.choreo_pause(2.5)
        return heads

    async def _resolve_confusion_flip(self, player_id: str, attacker) -> bool:
        """Confused Pokemon flip before attacking: heads proceeds into the
        normal attack; tails hurts the attacker for 30 raw damage instead."""
        flip = random.choice([0, 1])
        if coin_flips_forced_tails(self.board_state, player_id):
            flip = 1  # Contrary: the opponent's in-turn coins are all tails
        heads = flip == 0
        self.stat_add(player_id, "headsflipped", 1 if heads else 0)
        self.stat_add(player_id, "tailsflipped", 0 if heads else 1)
        await self.send_game_sequence(
            list(self.players.values()), GameSequence.FLIP_FOR_CONFUSION,
            [self._build_msg(
                OutboundMsg.MULTIPLE_COIN_FLIP_WITH_CONTEXT_EFFECT.value,
                {
                    "gameID": self.game_id,
                    "resultLst": [flip],
                    "title": {"id": TEXT_CONFUSION_CHECK},
                    "gameText": {"id": TEXT_CONFUSION_PROCEEDS if heads else TEXT_CONFUSION_HURT},
                    "source": attacker.entity_id,
                    "targets": [attacker.entity_id],
                },
            )],
        )
        # needs live client verification: confusion-heads pulled-out card tuck
        await self.choreo_pause(3.0)
        if heads:
            return True
        knocked_out = await self._apply_raw_damage(
            attacker, 10 * self.confusion_counters.get(attacker.entity_id, 3),
            GameSequence.HURT_FROM_CONFUSION.value
        )
        if knocked_out:
            await self._resolve_raw_knockout(attacker)
        return False

    async def _run_active_placement(self, player_id: str, done_players: set):
        """Drives one player's required Active Pokemon pick.

        The offer itself is sent with forced=false (a forced bare root
        selection would label the Next button "End Turn"), and the
        PauseOnPromptEffect override hides the button entirely; a premature
        Done/skip reply (selection=null) is simply re-offered.
        """
        player = self.players[player_id]
        board = self.board_state
        active_area = board.find_player_area(player_id, "activePokemonArea")
        if not active_area:
            logging.error(f"[Session {self.game_id}] Missing active area for {player_id}.")
            return

        try:
            if isinstance(player, AIPlayer):
                basics = board.setup_active_candidates(
                    player_id, self._going_second(player_id))
                if basics:
                    choice = await player.brain.pick_setup_active(
                        self, player_id, basics, default=basics[0])
                    choice = choice if choice in basics else basics[0]
                    await self._place_setup_card(player_id, choice.entity_id, active_area)
                return

            await self._send_pause_prompt(player, PROMPT_CHOOSE_ACTIVE)
            for _ in range(MAX_SELECTION_RETRIES):
                if active_area.children:
                    break
                basics = board.setup_active_candidates(
                    player_id, self._going_second(player_id))
                if not basics:
                    logging.error(
                        f"[Session {self.game_id}] {player.screen_name} has no Basic "
                        f"to place as Active; skipping placement."
                    )
                    break
                offer = self._placement_offer_value(
                    player_id, PROMPT_CHOOSE_ACTIVE, basics, TARGET_TYPE_ACTIVE
                )
                reply = await self.prompt_selection_message(
                    player,
                    OutboundMsg.SELECTION_WITH_TARGETS_REQUIRED.value,
                    offer,
                    expected_counter=offer["counter"],
                )
                picked = self._parse_placement_reply(reply, basics)
                if picked:
                    await self._place_setup_card(player_id, picked, active_area)
        finally:
            done_players.add(player_id)

        # Swap the "choose" prompt for the waiting prompt (or clear it if the
        # opponent already finished -- run_placement_phase closes the rest).
        if isinstance(player, NetworkPlayer):
            if self._opponent_id(player_id) in done_players:
                await self._send_close_pause_prompt(player)
            else:
                await self._send_pause_prompt(player, PROMPT_WAIT_OPPONENT_ACTIVE)

    async def _run_bench_placement(self, player_id: str, done_players: set):
        """Drives one player's optional Bench picks: one offer per placement,
        ended by Done (selection=null) or a full bench. Never auto-ended on an
        empty hand -- instant skips would leak that no Basics remain."""
        player = self.players[player_id]
        board = self.board_state
        bench_area = board.find_player_area(player_id, "bench")
        if not bench_area:
            logging.error(f"[Session {self.game_id}] Missing bench area for {player_id}.")
            return

        try:
            if isinstance(player, AIPlayer):
                cands = board.setup_bench_candidates(player_id, self._going_second(player_id))
                picks = await player.brain.pick_setup_bench(
                    self, player_id, cands, default=cands[:BENCH_CAPACITY])
                for card in [c for c in picks if c in cands][:BENCH_CAPACITY]:
                    await self._place_setup_card(player_id, card.entity_id, bench_area)
                return

            for _ in range(MAX_SELECTION_RETRIES):
                if len(bench_area.children) >= BENCH_CAPACITY:
                    logging.info(f"[Session {self.game_id}] {player.screen_name}'s bench is full.")
                    break
                basics = board.setup_bench_candidates(
                    player_id, self._going_second(player_id))
                logging.info(
                    f"[Session {self.game_id}] Offering {player.screen_name} a bench "
                    f"placement ({len(basics)} Basics in hand)."
                )
                offer = self._placement_offer_value(
                    player_id, PROMPT_CHOOSE_BENCH, basics, TARGET_TYPE_BENCH
                )
                reply = await self.prompt_selection_message(
                    player,
                    OutboundMsg.SELECTION_WITH_TARGETS_REQUIRED.value,
                    offer,
                    expected_counter=offer["counter"],
                )
                if reply.get("selection") is None:
                    # Null-selection Advance ("Done" button) = finished placing.
                    logging.info(f"[Session {self.game_id}] {player.screen_name} is done benching.")
                    break
                picked = self._parse_placement_reply(reply, basics)
                if picked:
                    await self._place_setup_card(player_id, picked, bench_area)
        finally:
            done_players.add(player_id)

        if isinstance(player, NetworkPlayer):
            if self._opponent_id(player_id) in done_players:
                await self._send_close_pause_prompt(player)
            else:
                await self._send_pause_prompt(player, PROMPT_WAIT_OPPONENT_SETUP)

    def _placement_offer_value(
        self,
        player_id: str,
        prompt_text: str,
        basics: List[Any],
        target_type: str,
    ) -> Dict[str, Any]:
        """Builds a SelectionWithTargetsRequired value for setup placement."""
        return {
            "gameID": self.game_id,
            "counter": self._next_selection_counter(player_id),
            "prompt": {"id": prompt_text},
            "offerLength": 60000,
            "startingTimestamp": int(time.time() * 1000),
            "forced": False,
            "targetType": target_type,
            "ignoreFirst": False,
            "selectionParams": {},
            "optimalPlayMap": [],
            "sourceID": None,
            "targetMap": {card.entity_id: [] for card in basics},
        }

    def _parse_placement_reply(
        self,
        reply: Dict[str, Any],
        basics: List[Any],
    ) -> Optional[str]:
        """Extracts and validates the placed card entity ID from a
        SelectionWithTargets reply."""
        selection = reply.get("selection")
        if not selection:
            return None
        if isinstance(selection, dict):
            card_id = selection.get("entityID")
        else:
            logging.warning(f"[Session {self.game_id}] Malformed placement reply: {reply}")
            return None

        valid_ids = {card.entity_id for card in basics}
        if card_id not in valid_ids:
            logging.warning(
                f"[Session {self.game_id}] Placement reply picked non-offered "
                f"entity {card_id}; re-offering."
            )
            return None
        return card_id

    async def _place_setup_card(self, player_id: str, card_entity_id: str, area) -> bool:
        """Moves a setup card into an area and echoes it as an InitialPick bracket."""
        if area.get_attribute(AttrID.NAME) == "bench":
            position = self.board_state.free_bench_slot(player_id)
        else:
            position = len(area.children)
        if not self.board_state.move_card(card_entity_id, area.entity_id):
            logging.warning(
                f"[Session {self.game_id}] Could not move {card_entity_id} "
                f"into {area.get_attribute(AttrID.NAME)}."
            )
            return False
        logging.info(
            f"[Session {self.game_id}] {self.players[player_id].screen_name} "
            f"placed {card_entity_id} into {area.get_attribute(AttrID.NAME)}."
        )
        await self.send_game_sequence(
            list(self.players.values()),
            GameSequence.INITIAL_PICK,
            [self._entity_moved_msg(card_entity_id, area.entity_id, position)],
        )
        return True

    async def _introduce_initial_pokemon(self):
        """Reveals each player's placed Pokemon to their opponent (simultaneous flip)."""
        for player_id, player in self.players.items():
            opponent_id = self._opponent_id(player_id)
            introduces = []
            for area_name in ("activePokemonArea", "bench"):
                area = self.board_state.find_player_area(opponent_id, area_name)
                for card in (area.children if area else []):
                    introduces.append(self._entity_introduced_msg(card))
            if introduces:
                await self.send_game_sequence(
                    [player],
                    GameSequence.INTRODUCE_INITIAL_POKEMON,
                    introduces,
                )

    async def _deal_prize_cards(self):
        """Deals PRIZE_COUNT face-down prize cards per player in one parallel bracket.

        Deliberately NO EntityIntroduced here: prize cards are hidden
        knowledge for both players (including their owner), and deck cards
        are never introduced until drawn, so the moves render as backs.
        """
        nested_sequences = []
        for player_id in self._turn_order():
            dealt = self.board_state.deal_from_deck(player_id, "prizePile", PRIZE_COUNT)
            logging.info(
                f"[Session {self.game_id}] Dealt {len(dealt)} prize cards to "
                f"{self.players[player_id].screen_name}."
            )
            player_moves = [
                self._entity_moved_msg(d["entity_id"], d["destination_id"], d["position"])
                for d in dealt
            ]
            if player_moves:
                nested_sequences.append(
                    NestedSequence(GameSequence.GROUPED_MOVE, player_moves)
                )

        if nested_sequences:
            await self.send_game_sequence(
                list(self.players.values()),
                GameSequence.DEAL_INITIAL_PRIZE_CARDS,
                nested_sequences,
            )

    async def run_pregame_coin_flip(self):
        """Runs the pre-game coin flip and go-first selection."""
        # 1. Choose the coin toss caller randomly
        player_ids = list(self.players.keys())
        caller_id = random.choice(player_ids)
        opponent_id = next(pid for pid in player_ids if pid != caller_id)
        self.coin_flip_caller_id = caller_id
        caller = self.players[caller_id]
        opponent = self.players[opponent_id]
        logging.info(f"[Session {self.game_id}] Selected {caller.screen_name} to call the coin toss.")

        # 2. Show the "opponent is picking Heads or Tails" coin screen on the
        #    non-caller. The bracket is sent complete (Start + offer + Stop) so
        #    the pump renders it immediately instead of waiting on the caller.
        await self.send_game_sequence(
            [opponent],
            GameSequence.OPPONENT_PICKING_HEADS_OR_TAILS,
            [self._build_msg(
                OutboundMsg.CUSTOM_CHOICE_OFFER_MESSAGE.value,
                self._choice_offer_value(caller_id, [PROMPT_HEADS, PROMPT_TAILS]),
            )],
        )

        # If caller is AI, schedule simulated call
        if isinstance(caller, AIPlayer):
            self._spawn(self._simulate_ai_coin_flip_call(caller_id))

        # 3. Prompt the caller and wait for their Heads/Tails pick
        self.game_phase = GamePhase.COIN_FLIP_WAIT_CHOICE
        choice_data = await self.prompt_selection_message(
            caller,
            OutboundMsg.COIN_FLIP_CHOICE_REQUIRED.value,
            {
                "gameID": self.game_id,
                "counter": 1,
                "prompt": {"id": ""},
                "offerLength": 30000,
                "startingTimestamp": int(time.time() * 1000),
                "sortType": PROMPT_SORT_COIN,
                "buttons": [{"id": PROMPT_HEADS}, {"id": PROMPT_TAILS}],
                "sourceEntity": None,
            },
        )
        # GameCustomChoice carries the picked button index in "selection"
        # (see Outgoing.CustomChoice in the client core assembly).
        choice = choice_data.get("selection")

        # 4. Flip the coin and play the result animation on both clients. The.
        actual_result = random.choice([0, 1])
        self.stat_add(caller_id, "headsflipped" if actual_result == 0 else "tailsflipped")
        player_entity = self.board_state.find_player_entity(caller_id)
        caller_entity_id = player_entity.entity_id if player_entity else EMPTY_SEQUENCE_ID

        await self.send_game_sequence(
            list(self.players.values()),
            GameSequence.INITIAL_COIN_FLIP,
            [self._build_msg(
                OutboundMsg.MULTIPLE_COIN_FLIP_WITH_CONTEXT_EFFECT.value,
                {
                    "gameID": self.game_id,
                    "resultLst": [actual_result],
                    "title": {"id": TEXT_COIN_TOSS_RESULT},
                    "gameText": {"id": TEXT_TAILS_RESULT if actual_result == 1 else TEXT_HEADS_RESULT},
                    "source": caller_entity_id,
                    "targets": [caller_entity_id],
                },
            )],
        )

        # Determine toss winner (result 0 = Heads = left button)
        if choice == actual_result:
            winner_id = caller_id
        else:
            winner_id = next(pid for pid in player_ids if pid != caller_id)

        self.coin_flip_winner_id = winner_id
        winner = self.players[winner_id]
        loser = self.players[next(pid for pid in player_ids if pid != winner_id)]
        logging.info(
            f"[Session {self.game_id}] {caller.screen_name} called "
            f"{PROMPT_TAILS if choice == 1 else PROMPT_HEADS}, coin landed "
            f"{PROMPT_TAILS if actual_result == 1 else PROMPT_HEADS} -> "
            f"{winner.screen_name} won the coin toss."
        )

        # Let the flip animation render before the next dialog state
        await asyncio.sleep(3.0)

        # 5. Show the "opponent is choosing to go first" state on the loser and
        #    prompt the winner on their live coin screen.
        await self.send_game_sequence(
            [loser],
            GameSequence.OPPONENT_CHOOSING_TO_GO_FIRST,
            [self._build_msg(
                OutboundMsg.CUSTOM_CHOICE_OFFER_MESSAGE.value,
                self._choice_offer_value(winner_id, [PROMPT_YES, PROMPT_NO]),
            )],
        )

        if isinstance(winner, AIPlayer):
            self._spawn(self._simulate_ai_go_first_call(winner_id))

        self.game_phase = GamePhase.COIN_FLIP_WAIT_GO_FIRST
        go_first_data = await self.prompt_selection_message(
            winner,
            OutboundMsg.GO_FIRST_CHOICE_REQUIRED.value,
            {
                "gameID": self.game_id,
                "counter": 2,
                "prompt": {"id": ""},
                "offerLength": 30000,
                "startingTimestamp": int(time.time() * 1000),
                "sortType": PROMPT_SORT_GO_FIRST,
                "buttons": [{"id": PROMPT_YES}, {"id": PROMPT_NO}],
                "sourceEntity": None,
            },
        )
        go_first_choice = go_first_data.get("selection")

        # Determine active starting player (choice 0 = Yes = winner goes first)
        if go_first_choice == 0:
            first_player_id = winner_id
        else:
            first_player_id = next(pid for pid in player_ids if pid != winner_id)

        first_player = self.players[first_player_id]
        self.first_player_id = first_player_id
        self.turn_state.first_player_id = first_player_id
        logging.info(f"[Session {self.game_id}] {first_player.screen_name} will go first.")

        # The empty bracket dismisses the coin screen without starting a client turn.
        await self.send_game_sequence(
            list(self.players.values()),
            GameSequence.ACTIVE_PLAYER_SET,
            [],
        )

        self.game_phase = GamePhase.MULLIGAN_PHASE

    async def _simulate_ai_coin_flip_call(self, account_id: str):
        await asyncio.sleep(1.5)
        choice = random.choice([0, 1])
        await self.receive_player_action(account_id, {"selection": choice, "counter": 1})

    async def _simulate_ai_go_first_call(self, account_id: str):
        await asyncio.sleep(1.5)
        await self.receive_player_action(account_id, {"selection": 0, "counter": 2})

    async def send_serialized_game_state(self, only_player_id: Optional[str] = None):
        """Builds and transmits the board layout tree wrapped in a SequenceMessage.

        With only_player_id set, sends to just that player (reconnect resync);
        otherwise to every distinct client (initial game start).
        """
        logging.info(f"[Session {self.game_id}] Building SerializedGameState via OOP BoardState.")
        if only_player_id is not None:
            recipients = [(only_player_id, self.players[only_player_id])]
        else:
            recipients = list(self._unique_recipients())
        async with self._wire_lock:
            for player_id, player in recipients:
                serialized_state = self.board_state.serialize(player_id)
                # The network router only strips the top-level messageName; the nested
                # envelope carries the class name in "name" instead.
                serialized_state.pop("messageName", None)
                payload = {
                    "sequenceID": EMPTY_SEQUENCE_ID,
                    "gameID": self.game_id,
                    "msg": {
                        "name": OutboundMsg.SERIALIZED_GAME_STATE.value,
                        "value": serialized_state,
                    },
                }
                await player.send_packet(OutboundMsg.SEQUENCE_MESSAGE.value, payload)


def _stack_descendants(entity) -> List[Any]:
    """Every entity attached under a Pokemon, depth-first."""
    out: List[Any] = []
    for child in entity.children:
        out.append(child)
        out.extend(_stack_descendants(child))
    return out
