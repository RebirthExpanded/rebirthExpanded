"""Stand-in for the competition engine package `cg` (cabt).

Only `cg.api` is provided, rewritten from the public cabt API reference
(https://matsuoinstitute.github.io/cabt/api.html): the enums, the observation
classes and the card-data functions the Z3rox agent reads. No engine code or
card data of the competition is included; the card data comes from this
server's own card pool (spirit.game.ai.z3rox_bot registers it), and the
search functions are not available.
"""
