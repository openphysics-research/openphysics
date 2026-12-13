---
# yaml-language-server: $schema=../schemas/skill-block-guide.schema.json
block_id: guide.parallel_codes
kind: guide
guide_id: parallel_codes
display_name: Parallel codes
skill_summary: "Distributed and multithreaded scientific code — domain decomposition, halos, reductions, restart: read before the first code that runs on more than one rank, thread, or device."
readers: [calculator, calculator-critic, coder, coder-critic, reviewer]
max_words: 600
---

A parallel code carries two decompositions. The physics one is the `Stage` graph. The machine one — ranks, threads, devices — is set by memory and hardware, not by the equations, and never appears in the graph. Everything below is about keeping the two apart.

# 1. The physics never sees the machine boundary

The `Form` carries the machine: a ghost layer — the cells beyond a rank's owned region that hold copies of its neighbours' values — sized by the widest stencil, the set of neighbouring cells an update reads, and filled before any kernel reads it; and an index map constructed once. A neighbour is reached only through that one named exchange, identically whether it is local or remote. A kernel that contains a rank number, or exchanges inside its own loop, has fused the two decompositions and cannot be checked on one rank — which is where every transformation is checked first.

# 2. The machine cuts are the machine's, and small

The parallel unit is sized by the machine: larger than its own ghost layer and otherwise as small as balance wants — far smaller than one per rank. It is a recorded input of the run, never a physics parameter. Where a ghost is filled two ways — a copy within a device and an exchange across the network — name the two apart: they cost and fail differently. Imbalance shows only in the wall clock of the slowest rank; measure there.

# 3. Portability is a third axis

The backend a kernel runs on is a `Form` choice at a seam, and the same operation is implemented once per backend behind one interface. Correctness is established on the portable path; a fast path is checked against it, so the backend that differs is the corruption the check names.

# 4. One owner of the schedule

Either a declared dependency list decides what runs when, or each element decides for itself on a broadcast signal — never both. Every rank executes every collective, in the same order. A rank that leaves a `Stage` early before a collective hangs the rest, and a hang is a failure that never reports: reduce first, decide identically on every rank, then abort collectively.

# 5. Checks across ranks

A check evaluated per rank without a reduction passes silently on every rank. The check with reach for a decomposition is a global invariant — a conserved total, a symmetry under reflecting the decomposition — because a wrong ghost-layer width, a ghost counted twice, or a neighbour off by one moves it, while a per-rank test of the kernel sees nothing. The one-rank and many-rank runs agree at the level of rounding, and that level is stated: floating-point reduction is not associative, so a different rank count sums in a different order. Bitwise agreement exists only under a deterministic reduction, and is then the stronger check.

# 6. Files are the contract and the resumption point

Between `Stage`s, complete files in common formats cross, and a later `Stage` resumes from them. Under decomposition the object of record also records the decomposition: one file written collectively, or one per rank plus the layout that produced them; a per-rank checkpoint restarts at the same rank count unless the record says otherwise. A checkpoint nothing has restarted from is not a checkpoint.

# 7. Language notes

`mpi4py`: lowercase `comm.allreduce` pickles objects, uppercase `comm.Allreduce` moves buffers — arrays go through the uppercase form with an explicit `op`. `MPI.jl`: `MPI.Init()` before any call, `MPI.Allreduce!` in place. A thread race is a wrong answer that varies between runs; the run repeated with one thread is its check.
