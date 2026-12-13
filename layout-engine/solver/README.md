# Direct metric solver

`metric_solver.h` is a C boundary over borrowed `level_problem` arrays and
128-bit variable keys. The solve returns owned original-variable levels,
inequality duals, equality duals, and an opaque retained basis. Its stages are:

1. Contract equalities through a checked weighted forest. Sum class costs,
   retain the strongest bound per ordered class pair (earliest original row on
   ties), and construct feasible labels. An inconsistent equality or positive
   bound cycle is infeasible. A feasible component with nonzero total cost has
   an unbounded translation direction.
2. Factor the reduced undirected graph into independent articulation blocks.
   Bottom-up component costs give each attachment its exact local coefficient.
   Compute labels within each block, then remove positive-cost, two-input sink
   max gadgets. A gadget becomes a bounded arc; its two original duals are the
   arc flow and its capacity minus that flow. Per-block artificial/potential
   guards select 32-bit or 64-bit costs; values and capacities remain 64-bit.
3. Match node keys using flat index slots, a mixed 64-bit key prefix, and full
   128-bit comparisons. After mapping nodes, match arcs by kind, ordered
   endpoints, and exact gadget owner. Ordinary arcs have no owner; gadget
   owners retain the semantic key or original-index fallback. Current arcs
   need no identity digest. Only articulation copies need a block namespace;
   other retained variables use the class key. Import the surviving tree edges
   as a forest, repair balances with artificial attachments, and use the
   selected candidate-list optimizer. Export only basic and upper arcs.
4. Recover gadget levels and duals, translate blocks at their articulation
   attachments, expand equality offsets, and normalize each full component to
   minimum level zero. Recover signed equality duals on the selected forest.
   Check every original constraint, complementary slackness, dual balance and
   primal/dual objective equality before exposing the result.

The mathematical result is exact integer optimization of the supplied full
problem. Keys and basis state affect initialization; they impose no position
constraint. The owner APIs never retain the caller's arrays. Binary basis
loading validates the `INCSTA04` version 4 representation once; downstream code
receives the typed forest. Arc records store kind and owner in a 32-byte disk
record (16-byte key and 16 bytes of fields). Sorted registries append one u32
index per record. Saving serializes the opaque owner without diagnostic files.
The alternative `INCSTA03` version 3 representation stores hashed arc identities;
its matching path remains available. Solving from v3
exports v4; saving an untouched v3 owner preserves v3. Sorted v3 arc registries
use digest order; v4 registries use (source, target, kind, owner) order.

Both formats use canonical XXH3-128 keys, with the pinned
[xxHash header and provenance](include/XXHASH.md). The 32-byte SHA-256 formats
`INCSTA01/02` are rejected, together with the checkpoint versions before
`OPCACHE3`; incompatible prior state requires a fresh solve. Compatible
state is reusable across executable rebuilds and native/Wasm backends.
The outer generation's SHA-256 section checksums are unchanged.

A block namespace hashes its lexicographically smallest semantic row tuple
(source class key, target class key, missing-key original-row fallback) once.
Tag 3 distinguishes this from the old minimum-of-all-row-hashes convention.
The scan remains linear without hashing each row. A changed canonical owner
can change articulation-copy matches and the selected tied optimum, but never
the numerical problem or its original-problem certificate.

The parent Makefile compiles these sources into `build/layout-native`, and
`make test-solver` runs their tests. LEMON's other headers come
from the pinned closure in `../../tools/release/layout-inputs/lemon-1.3.1/`.
Internal matching uses vendored xxHash; disk SHA-256 checksums belong to the
caller.
The core sources are `metric_solver.cc`, `metric_flow.cc`, and `metric_basis.cc`;
`passage_identity.cc` derives the metric variables' keys from authored identities.
The build uses C++17.

The interface accepts at most 2,000,000 input variables or total block-flow
vertices, 8,000,000 input rows or total flow arcs, and LEMON's signed index
range. Flow supply and finite-capacity magnitudes must fit the conservative
signed arithmetic budget. `RANGE` also covers invalid key/endpoint input and
an unrepresentable intermediate or original certificate. `NO_MEMORY`,
`INFEASIBLE`, and `UNBOUNDED` remain separate solve statuses. Basis persistence
has separate invalid-format and I/O statuses. No C++ exception escapes a C API.

Pivot counters measure compact-flow entering-arc steps; zero steps need not
describe movement of the final coordinates. Transport summaries retain the
resume, pivot, and basis-matching counts used by the runtime.

Known inferred costs are whole-table reduction, articulation discovery,
matching and allocation on every solve, including unchanged input. Strongest
bound lookup uses a flat U32 slot table referencing the existing reduced rows,
with exact endpoint comparisons and earliest-original-row ties. This avoids
one allocated hash node per distinct pair. The table has a power-of-two capacity
greater than twice the input inequality count and reuses the class-key scratch;
its allocation is O(E), even if contraction leaves few distinct pairs.
Strongest rows and per-block row lists are sorted; expected linear hash matching
has a quadratic worst case when prefixes collide. Arc slots reference existing
owners without copying them. Legacy import uses endpoint-only slots and can
compare every parallel owner per stored arc; this cost disappears after a
solved basis is saved as v4. Each max-gadget recovery uses
binary search in its block's vertices. Cyclic feasible-label construction can
scan O(VE) edges; DAGs use one topological traversal. The global label pass
establishes infeasibility precedence and is then discarded; block-local labels
repeat scans and allocations to preserve the selected narrow codec.
Articulation membership or
an anchor change can discard affected copies' basis hints.

`tests/metric_solver.test.cc` independently checks original certificates and
compares objectives/statuses with the ordinary C solver. It covers equalities,
strongest rows, compact gadgets, cycles, split/merged articulation blocks,
variable insertion/deletion/reindexing, cost/bound updates, sparse binary
persistence, legacy migration, sorted registries, parallel gadget owners,
malformed structural identities, invalid inputs, guarded wide costs, and large-offset bridges that
must retain local 32-bit costs.

The bundled `include/lemon/network_simplex.h` is LEMON 1.3.1's header with
the retained-forest and low-level changes applied. Its SHA-256 is
`0ec9f5413d487b6566cb061d537aa79446935dad66f2e06d2fd841faddbb8c1a`, and builds
read it directly. Its original notices and LEMON's Boost license are preserved
in `include/lemon/LICENSE`.
