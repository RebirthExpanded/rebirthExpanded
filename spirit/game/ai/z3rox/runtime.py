"""Runs the Z3rox agent (7th place, Kaggle PTCG AI Battle Challenge, MIT) inside
this server: each checkpoint loaded once and shared, one ZAgent per game.

Three checkpoints of the same code (MODELS): the Kaggle submission, which
plays the Dragapult ex / Blaziken ex list, and the Alakazam and Slowking
agents trained in the same league (upstream exploiter_alakazam_nightmine_v5,
exploiter_slowking_v3).

The upstream deploy file (funcnet4_agent.py, kept for reference) holds a single
game's state in module globals and loads the model at import, which suits a
Kaggle process playing one game. Here many bot games share one process, so:

- load() pins the feature flags the checkpoint was trained with (they are not
  stored in it; see the upstream main.py), puts this folder on sys.path for the
  agent's absolute imports (bytrl, funcnet, funcnet4, cg), and loads a
  checkpoint the first time it is asked for. The card pool must be registered
  in cg.api first. The flags are the same for every checkpoint; what differs
  between them (pointer belief, GRU zone input) is read off the weights.
- ZAgent keeps what upstream kept in globals per game: the GRU state, the KO
  tracker and the deck/prize tracker. Its act() is upstream agent() minus the
  lethal finder, which searches with the competition engine (not available).
- Inference runs on one dedicated worker thread (infer_async), so a forward
  pass never blocks the server's event loop and a shared model is never run
  from two threads at once.
"""
from __future__ import annotations

import asyncio
import logging
import os
import random
import sys
import threading
import traceback
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List, Optional

HERE = os.path.dirname(os.path.abspath(__file__))

# The submission's feature flags (upstream main.py). They decide the encoder
# and decoder row widths; a wrong one still loads but plays worse.
_FLAGS = {
    "FUNCNET_N_HAND_TOKENS": "12",
    "FUNCNET4_ENC": "8",
    "FUNCNET4_DEC": "8",
    "FUNCNET4_HEADS": "4",
    "FUNCNET4_NRG_FEAT": "1",
    "FUNCNET4_CNT_FEAT": "1",
    "FUNCNET4_UNLOCK_FEAT": "1",
    "FUNCNET4_DKR_FEAT": "1",
    "FUNCNET4_PRZ_FEAT": "1",
    "FUNCNET4_TGT_FEAT": "1",
    "FUNCNET4_BENCH_FEAT": "1",
    "FUNCNET4_LOC_FEAT": "1",
    "FUNCNET4_FEZ_MASK": "1",
    "FUNCNET4_ENERGY_STRICT": "0",
    "FUNCNET4_LETHAL": "0",
}

# model key -> checkpoint file in this folder
MODELS = {
    "dragapult": "model.pth",
    "alakazam": "model_alakazam.pth",
    "slowking": "model_slowking.pth",
}
DEFAULT_MODEL = "dragapult"

_lock = threading.Lock()
_loaded: Dict[str, "_Shared"] = {}   # model key -> its _Shared bundle
_executor: Optional[ThreadPoolExecutor] = None


class _Shared:
    """Modules and one checkpoint's model, shared by every ZAgent playing it."""

    def __init__(self, key: str):
        import numpy as np
        import torch
        from bytrl.actions import enumerate_actions
        from funcnet4.encoding import get_encoder_input, get_decoder_input
        from funcnet4.model import FuncNetTF, infer_action_attention
        from funcnet4.spec import (DKR_FEAT, PRZ_FEAT, NUM_WORDS, LOC_FEAT, ENC_DENSE_DIM_TF)
        from cg.api import to_observation_class

        self.np, self.torch = np, torch
        self.enumerate_actions = enumerate_actions
        self.get_encoder_input = get_encoder_input
        self.get_decoder_input = get_decoder_input
        self.to_observation_class = to_observation_class

        torch.set_num_threads(max(1, int(os.environ.get("SPIRIT_BOT_TORCH_THREADS", "2"))))
        sd = torch.load(os.path.join(HERE, MODELS[key]), map_location="cpu")
        sd = {k: (v.float() if v.is_floating_point() else v) for k, v in sd.items()}
        dm = int(sd["encoder.layers.0.self_attn.in_proj_weight"].shape[1])
        ff = int(sd["encoder.layers.0.linear1.weight"].shape[0])
        attn_kw = infer_action_attention(sd)
        recurrent = "gru" if any(k.startswith("rnn.") for k in sd) else "none"
        rec_hidden = int(sd["rnn.weight_hh_l0"].shape[1]) if recurrent != "none" else 256
        vbins = int(sd["value_dist_head.weight"].shape[0]) if "value_dist_head.weight" in sd else 0
        heads = int(os.environ.get("FUNCNET4_HEADS", str(max(1, dm // 64))))
        model = FuncNetTF(dm, heads, ff, int(os.environ["FUNCNET4_ENC"]), int(os.environ["FUNCNET4_DEC"]),
                          recurrent=recurrent, rec_hidden=rec_hidden, value_bins=vbins, **attn_kw).eval()
        missing, unexpected = model.load_state_dict(sd, strict=False)
        if missing or unexpected:
            raise RuntimeError(f"checkpoint arch mismatch: missing={list(missing)[:8]} "
                               f"unexpected={list(unexpected)[:8]}")
        self.model = model
        self.dkr = bool(DKR_FEAT and getattr(model, "num_words", None) == NUM_WORDS)
        self.loc = bool(LOC_FEAT and getattr(model, "enc_in_dim", 0) == ENC_DENSE_DIM_TF)
        self.prz = bool(PRZ_FEAT)
        logging.info(f"[Z3rox] model {key} loaded: d{dm} ff{ff} words={model.num_words} dkr={self.dkr} loc={self.loc}")


def _ensure_path() -> None:
    for key, value in _FLAGS.items():
        os.environ[key] = value
    if HERE not in sys.path:
        sys.path.insert(0, HERE)


def api():
    """The `cg.api` module the agent imports (top-level name, from this
    folder). Register the card pool through this one, not through the
    package path spirit.game.ai.z3rox.cg.api: that would be a second module
    object holding its own, empty, card list."""
    import importlib
    _ensure_path()
    return importlib.import_module("cg.api")


def load(model: str = DEFAULT_MODEL) -> _Shared:
    """Imports the agent and loads checkpoint `model` (once). api().register_card_data
    must have run before the first call."""
    global _executor
    with _lock:
        if model in _loaded:
            return _loaded[model]
        if model not in MODELS:
            raise KeyError(f"Z3rox: unknown model {model!r}")
        _ensure_path()
        if not api().all_card_data():
            raise RuntimeError("Z3rox: card pool not registered (api().register_card_data)")
        _loaded[model] = _Shared(model)
        if _executor is None:
            _executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="z3rox-infer")
        return _loaded[model]


class ZAgent:
    """One game's worth of agent state. `deck` is the 60 card ids it plays
    (competition ids, as the model knows them); `model` a key of MODELS."""

    def __init__(self, deck: List[int], model: str = DEFAULT_MODEL):
        self.shared = load(model)
        self.deck = list(deck)
        self.state = None
        self.ko_tracker = None
        self.prize_tracker = None
        if (self.shared.dkr and self.shared.prz) or self.shared.loc:
            from funcnet4.deck_tracker import DeckPrizeTracker
            self.prize_tracker = DeckPrizeTracker(self.deck)
        self.last_fallback: Optional[str] = None

    def reset(self) -> None:
        self.state = None
        if self.ko_tracker is not None:
            self.ko_tracker.reset()
        if self.prize_tracker is not None:
            self.prize_tracker.reset()

    def act(self, obs_dict: Dict[str, Any]) -> List[int]:
        """Upstream agent() for one decision: the chosen option indices."""
        sh = self.shared
        self.last_fallback = None
        try:
            sel = obs_dict.get("select")
            if sel is None:
                self.reset()
                return list(self.deck)
            n = len(sel["option"])
            if n == 0 or sel["maxCount"] == 0:
                return []
            o = sh.to_observation_class(obs_dict)
            pre_ko = None
            try:
                if self.ko_tracker is None:
                    from funcnet4.lethal_dragapult_dusknoir import KOTracker
                    self.ko_tracker = KOTracker()
                self.ko_tracker.observe(o)
                pre_ko = self.ko_tracker.pre_ko(o.current.yourIndex)
            except Exception:
                pre_ko = None
            if self.prize_tracker is not None:
                self.prize_tracker.observe(o)
            actions = sh.enumerate_actions(o.select)
            if len(actions) == 1:
                return list(actions[0])
            np, torch = sh.np, sh.torch
            esv = sh.get_encoder_input(o, self.deck, dkr=sh.dkr, loc=sh.loc,
                                       prize_tracker=self.prize_tracker)
            dsv = sh.get_decoder_input(o, actions, bench_vals=None)
            de = np.asarray(esv.dense, dtype=np.float32)
            dd = np.asarray(dsv.dense, dtype=np.float32)
            with torch.inference_mode():
                _, policy, new_state = sh.model(
                    torch.tensor(de).view(-1, de.shape[-1]),
                    torch.tensor(np.asarray(esv.role, dtype=np.int64)),
                    torch.tensor(dd).view(-1, dd.shape[-1]),
                    torch.tensor(np.asarray(dsv.plane, dtype=np.int64)),
                    state=self.state)
            self.state = new_state
            sc = policy[0]
            idx = int(sc.argmax())
            try:
                from funcnet4.lethal_dragapult_dusknoir import (
                    mask_dead_counter_targets, mask_dominated_main)
                keep = mask_dead_counter_targets(o, actions)
                if keep is None:
                    keep, _tag = mask_dominated_main(o, actions, pre_ko=pre_ko, energy_slack=1)
                if keep is not None:
                    idx = int(max(keep, key=lambda k: float(sc[k])))
            except Exception:
                idx = int(sc.argmax())
            return list(actions[idx])
        except Exception:
            self.last_fallback = traceback.format_exc(limit=4)
            logging.warning(f"[Z3rox] decision failed, random legal move: "
                            f"{self.last_fallback.strip().splitlines()[-1]}")
            sel = obs_dict.get("select") or {}
            if not sel or not sel.get("maxCount"):
                return []
            return random.sample(range(len(sel["option"])), min(sel["maxCount"], len(sel["option"])))

    async def act_async(self, obs_dict: Dict[str, Any]) -> List[int]:
        """act() on the inference thread, awaited from the event loop."""
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(_executor, self.act, obs_dict)
