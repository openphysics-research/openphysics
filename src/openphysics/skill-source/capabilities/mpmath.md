---
# yaml-language-server: $schema=../schemas/skill-block-capability.schema.json
block_id: capability.mpmath
kind: capability
capability_id: mpmath
display_name: mpmath

pointer: "mpmath gives arbitrary-precision floats for high-precision numeric cross-checks."

max_words: 150
---

mpmath is arbitrary-precision floating point: use it to cross-check a double-precision
result at higher precision, or where catastrophic cancellation makes 64-bit floats
untrustworthy.

- Set working precision with `mp.dps` (decimal digits) or `mp.prec` (bits) before
  computing; it is global interpreter state, so set it explicitly rather than assuming.
- Build values from mpmath constructors (`mpf`, `mpc`, `mpmath.pi`) — feeding a Python
  float in already discards precision at that point.
- A stable result should agree across two precisions (e.g. 15 vs 50 digits); divergence
  flags an ill-conditioned computation, not just rounding.
