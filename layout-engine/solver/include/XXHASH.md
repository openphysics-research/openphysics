# xxHash

`xxhash.h` is the unmodified v0.8.3 header from
https://raw.githubusercontent.com/Cyan4973/xxHash/v0.8.3/xxhash.h.

SHA-256: `17973c0dc49d9854ca26caa191f0e12f7a424b68858d9a78de3860d959d85e4b`.

The BSD-2-Clause notice is retained at the top of the header and copied into
`../../../tools/release/native-licenses/XXHASH-LICENSE.txt` for binary packaging.

The metric adapter uses canonical XXH3-128 bytes for semantic correspondence.
These keys are internal matching hints, not authentication. Generation section
checksums use SHA-256.
