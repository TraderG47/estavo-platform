#!/usr/bin/env python3
"""check_layers.py <base manifest.json> <release manifest.json>: the pushed release must be the base's layers,
untouched, plus a small amount of new data. Prints the config digest (the image id on the deploy host, overlay2)."""
import json
import sys

LIMIT_MB = 20
base, release = (json.load(open(p)) for p in sys.argv[1:3])
shared = [layer["digest"] for layer in base["layers"]]
assert [layer["digest"] for layer in release["layers"][:len(shared)]] == shared, \
    "the release does not reuse the base layers byte for byte: the deploy host would download the base again"
new = release["layers"][len(shared):]
size = sum(layer["size"] for layer in new) / 1e6
print(f"Base: {len(shared)} layers, {sum(l['size'] for l in base['layers']) / 1e6:.1f} MB compressed")
print(f"Release adds: {len(new)} layer(s), {size:.2f} MB compressed")
print(f"Image id on the deploy host (config digest): {release['config']['digest']}")
assert size < LIMIT_MB, f"the release adds {size:.1f} MB, over the {LIMIT_MB} MB limit"
