from spirit.game.data_utils import reprint, sibling_card
from spirit.game.attributes import Rarities

# Errata: every print plays the newest text (the SV10 script) -- "Shuffle up
# to 5 Pokemon from your discard pile into your deck."
card = reprint(sibling_card(__file__, "../SV10/SacredAsh_168.py"),
               collector_number=96, rarity=Rarities.Uncommon,
               guid="19dfbf2e-0227-5ef8-8e9d-9ad1190c6e3f",
               set_code="XY2", key="XY2", regulation_mark="")
