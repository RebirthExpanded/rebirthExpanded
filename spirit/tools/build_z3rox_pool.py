"""Builds the Z3rox agent's view of this server's card pool (developer tool).

Three steps, because the text encoder lives in its own environment:

  1. export   (server venv)
     python -m spirit.tools.build_z3rox_pool export --cabt-csv EN_Card_Data.csv --work DIR
     Groups our card definitions by identity (reprints = one card), matches each
     competition card (cabt id, from a card list such as EN_Card_Data.csv: id, name,
     expansion, number, HP) to ours by expansion + number, and writes DIR/export.json
     with every identity's texts.

  2. embed    (an environment with numpy + sentence-transformers)
     python build_z3rox_pool.py embed --work DIR --tables spirit/game/ai/z3rox/out
     Encodes the texts with all-mpnet-base-v2 exactly as upstream build_text_tables.py
     does. Competition attacks get their competition id by nearest neighbour against the
     shipped attack_text_emb.npy (the ids are not in the card list); everything not in
     the competition pool gets a new embedding. Writes DIR/embed.npz + DIR/embed.json.

  3. finalize (server venv)
     python -m spirit.tools.build_z3rox_pool finalize --work DIR
     Assigns ids (competition ids kept; new ones after them) and writes
     spirit/game/ai/z3rox/pool_map.json and the widened out/card_text_emb.npy and
     out/attack_text_emb.npy (float16). The atom tables are left as shipped: rows past
     them read as zeros.

The competition card list and engine are for competition use: they are read here only
to find which of our cards are the competition's, and are not stored.
"""
from __future__ import annotations

import argparse
import csv
import json
import logging
import os
import re
import sys

UPSTREAM_CARDS = 1268    # competition card_count (max card id + 1)
UPSTREAM_ATTACKS = 1557  # competition attack_count
BASIC_ENERGY = {1: "Grass", 2: "Fire", 3: "Water", 4: "Lightning",
                5: "Psychic", 6: "Fighting", 7: "Darkness", 8: "Metal"}
TYPE_NAME = {0: "Colorless", 1: "Grass", 2: "Fire", 3: "Water", 4: "Lightning", 5: "Psychic",
             6: "Fighting", 7: "Darkness", 8: "Metal", 9: "Dragon"}


def _norm_name(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (name or "").lower().replace("é", "e"))


# ----------------------------------------------------------------------
# Upstream text formats (build_text_tables.py)
# ----------------------------------------------------------------------

def card_blob(name, skills, attacks):
    """upstream card_blob: name + ability and attack text, '' when no effect text."""
    if not any(s["text"] for s in skills) and not any(a["text"] for a in attacks):
        return ""
    parts = [name]
    for s in skills:
        if s["text"]:
            parts.append("Ability: " + " ".join(p for p in (s["name"], s["text"]) if p))
    for a in attacks:
        bits = [a["name"]] + ([f"({a['damage']} damage)"] if a["damage"] else []) + ([a["text"]] if a["text"] else [])
        if a["text"] or a["damage"]:
            parts.append("Attack: " + " ".join(b for b in bits if b))
    return "\n".join(p for p in parts if p).strip()


def plain_pokemon_blob(f, attacks):
    """upstream fallback for a Pokemon without effect text."""
    stage = "Basic" if f["basic"] else ("Stage 1" if f["stage1"] else ("Stage 2" if f["stage2"] else ""))
    kind = TYPE_NAME.get(f["energyType"], "")
    moves = ", ".join(f"{a['name']} {a['damage'] or 0}" for a in attacks)
    return f"{f['name']}. {stage} {kind} Pokemon, {f['hp']} HP. Attacks: {moves}.".replace("  ", " ")


def attack_blob(a):
    bits = [a["name"]] + ([f"({a['damage']} damage)"] if a["damage"] else []) + [a["text"]]
    return " ".join(b for b in bits if b).strip()


# ----------------------------------------------------------------------
# 1. export
# ----------------------------------------------------------------------

def cmd_export(args):
    sys.path.insert(0, os.getcwd())
    logging.disable(logging.CRITICAL)
    from spirit.game.scripts.cards import loader
    loader.load_all()
    from spirit.game.data_utils import CARD_DEFS_BY_GUID
    from spirit.game.starter_content import SET_CODE_MAP
    from spirit.game.ai import z3rox_pool as zp

    identities = {}      # key -> {"guids": [...], "fields":..., "attacks": [...]}
    by_print = {}        # (set, number) -> key
    for guid, d in CARD_DEFS_BY_GUID.items():
        # The basic Energy that decklists resolve to ("Fire Energy Energy 2") lives in the
        # Free_Energy set and has no display name; keep it, it is what the bot's decks hold.
        if getattr(d, "key", None) in (None, "CUSTOM") or not (
                getattr(d, "display_name", None) or getattr(d, "key", None) == "Free_Energy"):
            continue
        try:
            key = repr(zp.identity_key(d))
            fields = zp.card_fields(d)
        except Exception as e:  # a definition the converter can't read: leave it out (id 0)
            print("skip", guid, d.display_name, e)
            continue
        ent = identities.setdefault(key, {"guids": [], "fields": fields, "attacks": []})
        ent["guids"].append(guid)
        if not ent["attacks"]:
            ent["attacks"] = [{"ability_ids": [a.ability_id], **zp.attack_fields(a)}
                              for a in zp.attacks_of(d)]
        else:
            for slot, a in zip(ent["attacks"], zp.attacks_of(d)):
                slot["ability_ids"].append(a.ability_id)
        by_print[(str(d.key).upper(), int(d.collector_number or 0))] = key

    # competition cards: id, name, expansion, number, hp (one row per attack)
    cabt = {}
    with open(args.cabt_csv, encoding="utf-8") as f:
        for r in csv.DictReader(f):
            cid = int(r["Card ID"])
            cabt.setdefault(cid, {"name": r["Card Name"], "set": r["Expansion"], "no": r["Collection No."],
                                  "hp": int(r["HP"] or 0), "moves": []})
            if r["Move Name"] not in ("", "n/a"):
                cabt[cid]["moves"].append(r["Move Name"])
    by_name = {}
    for key, ent in identities.items():
        by_name.setdefault(_norm_name(ent["fields"]["name"]), []).append(key)

    import difflib
    # ids 1-8 by name: Fairy Energy also provides Psychic here, so the type alone would let it
    # take Psychic Energy's id
    basic_energy = {cid: k for k, ent in identities.items() if ent["fields"]["cardType"] == 5
                    for cid, t in BASIC_ENERGY.items()
                    if _norm_name(ent["fields"]["name"]) == _norm_name(f"{t} Energy")}
    matched, unmatched = {}, []
    for cid, c in sorted(cabt.items()):
        key = None
        if cid in BASIC_ENERGY:  # "Basic {G} Energy" ... ids 1-8 in type order
            key = basic_energy.get(cid)
            if key is not None and key not in matched.values():
                matched[cid] = key
                continue
        local = SET_CODE_MAP.get((c["set"] or "").upper())
        if local and str(c["no"]).isdigit():
            key = by_print.get((local.upper(), int(c["no"])))
        if key is not None and difflib.SequenceMatcher(
                None, _norm_name(identities[key]["fields"]["name"]), _norm_name(c["name"])).ratio() < 0.85:
            key = None
        if key is None:
            # same card under another print: same name, same HP, same attack names
            cands = [k for k in by_name.get(_norm_name(c["name"]), [])
                     if identities[k]["fields"]["hp"] == c["hp"]
                     and sorted(_norm_name(a["name"]) for a in identities[k]["attacks"])
                     == sorted(_norm_name(m) for m in c["moves"])]
            key = cands[0] if cands else None
        if key is None:  # last resort: a close name with the same HP (spelling differences)
            target = _norm_name(c["name"])
            scored = [(difflib.SequenceMatcher(None, nm, target).ratio(), k)
                      for nm, ks in by_name.items() for k in ks
                      if identities[k]["fields"]["hp"] == c["hp"]
                      and abs(len(nm) - len(target)) <= 4]
            best = max(scored, default=(0, None))
            key = best[1] if best[0] >= 0.88 else None
        if key is None:
            unmatched.append((cid, c["name"], c["set"], c["no"]))
            continue
        if key in matched.values():
            continue  # a second competition id for a card we already have
        matched[cid] = key

    out = {"identities": identities, "cabt": {str(cid): key for cid, key in matched.items()}}
    os.makedirs(args.work, exist_ok=True)
    with open(os.path.join(args.work, "export.json"), "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False)
    print(f"identities {len(identities)}, competition cards matched {len(matched)}/{len(cabt)}")
    for u in unmatched[:40]:
        print("  unmatched", u)
    if len(unmatched) > 40:
        print(f"  ... {len(unmatched) - 40} more")


# ----------------------------------------------------------------------
# 2. embed
# ----------------------------------------------------------------------

def cmd_embed(args):
    import numpy as np
    from sentence_transformers import SentenceTransformer

    ex = json.load(open(os.path.join(args.work, "export.json"), encoding="utf-8"))
    ids = ex["identities"]
    cabt_keys = set(ex["cabt"].values())
    model = SentenceTransformer("all-mpnet-base-v2", device="cpu")

    def encode(texts):
        if not texts:
            return np.zeros((0, 768), np.float32)
        return np.asarray(model.encode(texts, convert_to_numpy=True, normalize_embeddings=True,
                                       batch_size=64), dtype=np.float32)

    # attacks of competition cards -> competition attack ids (nearest shipped row)
    # the shipped rows only: after a finalize the table also holds our new attacks
    shipped = np.load(os.path.join(args.tables, "attack_text_emb.npy"))[:UPSTREAM_ATTACKS].astype(np.float32)
    shipped_norm = shipped / np.maximum(np.linalg.norm(shipped, axis=1, keepdims=True), 1e-9)
    slots, texts = [], []
    for key in sorted(cabt_keys):
        for i, a in enumerate(ids[key]["attacks"]):
            slots.append((key, i))
            texts.append(attack_blob(a))
    vecs = encode(texts)
    sims = vecs @ shipped_norm.T
    best = sims.argmax(axis=1)
    attack_match = {}
    weak = 0
    for (key, i), j, row in zip(slots, best, sims):
        score = float(row[j])
        if score >= 0.97:
            attack_match[f"{key}|{i}"] = int(j)
        else:
            weak += 1
    print(f"competition attacks matched {len(attack_match)}/{len(slots)} (cos >= 0.97); {weak} left as new")

    # new cards: everything outside the competition pool. Every one gets an id (its
    # static features -- card type, HP, cost -- come from the card data); the text row
    # is zero when there is no text to encode (our Trainer definitions carry none).
    new_card_keys, texts, text_rows = [], [], []
    for key in sorted(ids):
        if key in cabt_keys:
            continue
        ent = ids[key]
        f = ent["fields"]
        blob = card_blob(f["name"], f["skills"], ent["attacks"])
        if not blob and f["cardType"] == 0:
            blob = plain_pokemon_blob(f, ent["attacks"])
        elif not blob and f["cardType"] == 5 and f["energyType"] in BASIC_ENERGY:
            t = BASIC_ENERGY[f["energyType"]]
            blob = f"Basic {t} Energy. Provides one {t} Energy."
        if blob:
            text_rows.append(len(new_card_keys)); texts.append(blob)
        new_card_keys.append(key)
    card_vecs = np.zeros((len(new_card_keys), 768), np.float32)
    if texts:
        card_vecs[text_rows] = encode(texts)

    # new attacks: attacks not matched to a competition id
    new_atk_slots, new_atk_texts = [], []
    for key in sorted(ids):
        for i, a in enumerate(ids[key]["attacks"]):
            if f"{key}|{i}" not in attack_match:
                new_atk_slots.append(f"{key}|{i}"); new_atk_texts.append(attack_blob(a))
    atk_vecs = encode(new_atk_texts)

    np.savez(os.path.join(args.work, "embed.npz"), cards=card_vecs, attacks=atk_vecs)
    with open(os.path.join(args.work, "embed.json"), "w", encoding="utf-8") as f:
        json.dump({"attack_match": attack_match, "card_keys": new_card_keys,
                   "attack_slots": new_atk_slots}, f, ensure_ascii=False)
    print(f"new card rows {len(card_vecs)}, new attack rows {len(atk_vecs)}")


# ----------------------------------------------------------------------
# 3. finalize
# ----------------------------------------------------------------------

def cmd_finalize(args):
    import numpy as np
    root = os.path.join(os.getcwd(), "spirit", "game", "ai", "z3rox")
    ex = json.load(open(os.path.join(args.work, "export.json"), encoding="utf-8"))
    em = json.load(open(os.path.join(args.work, "embed.json"), encoding="utf-8"))
    vec = np.load(os.path.join(args.work, "embed.npz"))
    ids = ex["identities"]

    card_id = {key: int(cid) for cid, key in ex["cabt"].items()}
    next_card = UPSTREAM_CARDS
    for key in em["card_keys"]:
        card_id[key] = next_card
        next_card += 1
    attack_id = {slot: aid for slot, aid in em["attack_match"].items()}
    next_attack = UPSTREAM_ATTACKS
    for slot in em["attack_slots"]:
        attack_id[slot] = next_attack
        next_attack += 1

    cards_map, attacks_map = {}, {}
    for key, ent in ids.items():
        cid = card_id.get(key)
        if cid is None:
            continue
        for guid in ent["guids"]:
            cards_map[guid] = cid
        for i, a in enumerate(ent["attacks"]):
            aid = attack_id.get(f"{key}|{i}")
            if aid is not None:
                for ability_id in a["ability_ids"]:
                    attacks_map[ability_id] = aid

    def widen(name, rows, new_vecs, start):
        shipped = np.load(os.path.join(root, "out", name)).astype(np.float32)[:start]
        table = np.zeros((rows, shipped.shape[1]), np.float32)
        table[:shipped.shape[0]] = shipped
        table[start:start + len(new_vecs)] = new_vecs
        np.save(os.path.join(root, "out", name), table.astype(np.float16))
        print(f"out/{name}: {table.shape} float16")

    widen("card_text_emb.npy", next_card, vec["cards"], UPSTREAM_CARDS)
    widen("attack_text_emb.npy", next_attack, vec["attacks"], UPSTREAM_ATTACKS)
    with open(os.path.join(root, "pool_map.json"), "w", encoding="utf-8") as f:
        json.dump({"cards": cards_map, "attacks": attacks_map, "unknown_card": 0,
                   "card_count": next_card, "attack_count": next_attack}, f, separators=(",", ":"))
    print(f"pool_map.json: {len(cards_map)} card definitions, {len(attacks_map)} attacks")


def main():
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("export"); e.add_argument("--cabt-csv", required=True); e.add_argument("--work", required=True)
    m = sub.add_parser("embed"); m.add_argument("--work", required=True); m.add_argument("--tables", required=True)
    f = sub.add_parser("finalize"); f.add_argument("--work", required=True)
    args = p.parse_args()
    {"export": cmd_export, "embed": cmd_embed, "finalize": cmd_finalize}[args.cmd](args)


if __name__ == "__main__":
    main()
