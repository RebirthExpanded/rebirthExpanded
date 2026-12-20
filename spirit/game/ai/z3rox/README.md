# Z3rox bot

The 7th-place agent of the Kaggle "PTCG AI Battle Challenge" (simulation track, 7th of
6,807), by Giovanni (github.com/Z3rox-dev/pokemon-tcg-7th-place-transformer-agent), MIT
licence (`LICENSE`). Upstream README: `README_upstream.md`.

## What is vendored

From the upstream repository's root (the cleaned-up final version):

- `bytrl/`, `funcnet/`, `funcnet4/` — encoder, model and helpers, unchanged.
- `model.pth` — the submission checkpoint (10.7M parameters).
- `model_alakazam.pth`, `deck_alakazam.csv` — upstream `exploiter_alakazam_nightmine_v5/`:
  an Alakazam agent trained in the same league (9.7M parameters, final checkpoint of
  9 August) and its list. Its bundle's code is the submission bundle's, file for file,
  and its tables are the root's; only the weights and deck differ. It has no pointer
  belief and no GRU zone input, which the loader reads off the weights.
- `model_slowking.pth`, `deck_slowking.csv` — upstream `exploiter_slowking_v3/`, the
  Slowking agent of the same league (final checkpoint of 13 August), same code and
  tables, its own weights and list.
- `out/` — the card and attack tables (text embeddings, effect "atom" features),
  indexed by the competition engine's card / attack ids.
- `deck.csv` — the Dragapult ex / Blaziken ex list the model was trained to play
  (competition card ids).
- `build_text_tables.py` — upstream's builder for the text-embedding tables.
- `funcnet4_agent.py` — upstream's Kaggle deploy file, kept for reference only. It
  holds one game in module globals and loads at import; do not import it here.

Not vendored: the competition engine (`cg/`, competition use only), the Kaggle bundle
copy.

## What is ours

- `cg/api.py` — stand-in for the engine's `cg.api`, rewritten from the public cabt API
  reference (https://matsuoinstitute.github.io/cabt/api.html): the enums with their
  documented values, the observation classes, `to_observation_class`, and
  `all_card_data()` / `all_attack()` serving the card pool this server registers. The
  search functions raise: there is no engine to search with, so the lethal finder
  (which searches) is off.
- `runtime.py` — loads each checkpoint (`MODELS`) once per process and gives each game
  its own `ZAgent` (GRU state, KO and prize trackers). Inference runs on one worker
  thread. Each checkpoint after the first adds about 50 MB.

Register the card pool through `runtime.api()` (the top-level `cg.api` the agent
imports), never through `spirit.game.ai.z3rox.cg.api`, which would be a second,
empty module object.

## Card pool (`pool_map.json`, `out/`)

`spirit/tools/build_z3rox_pool.py` maps this server's cards onto the ids the model
knows (see its docstring for the three steps):

- competition cards keep their competition id (all 1,267 matched by expansion + number,
  name and HP); reprints share one id;
- competition attacks keep their competition id where the text embedding matches the
  shipped row (1,458 of 1,554); the rest get new ids;
- every other card / attack gets a new id after the competition's (1268+ / 1557+),
  with a text embedding built the upstream way (all-mpnet-base-v2). Their effect "atom"
  rows cannot be rebuilt and read as zeros.

`out/card_text_emb.npy` and `out/attack_text_emb.npy` are the widened tables (float16);
the atom tables are as shipped. `spirit.game.ai.z3rox_pool.register()` builds the
CardData / Attack list from our definitions and this map at start-up.

Re-run the tool after adding cards; a card missing from the map reads as id 0 (zeros).
