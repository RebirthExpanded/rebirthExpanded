# Z3rox bot

The 7th-place agent of the Kaggle "PTCG AI Battle Challenge" (simulation track, 7th of
6,807), by Giovanni (github.com/Z3rox-dev/pokemon-tcg-7th-place-transformer-agent), MIT
licence (`LICENSE`). Upstream README: `README_upstream.md`.

## What is vendored

From the upstream repository's root (the cleaned-up final version):

- `bytrl/`, `funcnet/`, `funcnet4/` — encoder, model and helpers, unchanged.
- `model.pth` — the submission checkpoint (10.7M parameters).
- `out/` — the card and attack tables (text embeddings, effect "atom" features),
  indexed by the competition engine's card / attack ids.
- `deck.csv` — the Dragapult ex / Blaziken ex list the model was trained to play
  (competition card ids).
- `build_text_tables.py` — upstream's builder for the text-embedding tables.
- `funcnet4_agent.py` — upstream's Kaggle deploy file, kept for reference only. It
  holds one game in module globals and loads at import; do not import it here.

Not vendored: the competition engine (`cg/`, competition use only), the Kaggle bundle
copy and the two exploiter agents.

## What is ours

- `cg/api.py` — stand-in for the engine's `cg.api`, rewritten from the public cabt API
  reference (https://matsuoinstitute.github.io/cabt/api.html): the enums with their
  documented values, the observation classes, `to_observation_class`, and
  `all_card_data()` / `all_attack()` serving the card pool this server registers. The
  search functions raise: there is no engine to search with, so the lethal finder
  (which searches) is off.
- `runtime.py` — loads the model once per process and gives each game its own
  `ZAgent` (GRU state, KO and prize trackers). Inference runs on one worker thread.

Register the card pool through `runtime.api()` (the top-level `cg.api` the agent
imports), never through `spirit.game.ai.z3rox.cg.api`, which would be a second,
empty module object.
