// Binary forest persistence.
#include "metric_backend.hpp"

#include <cerrno>
#include <cstring>
#include <cstdlib>
#include <fstream>
#include <numeric>
#include <system_error>
#include <tuple>

namespace metric_backend {
constexpr std::uint64_t max_file_bytes = UINT64_C(1073741824);
constexpr std::uint32_t sorted_flag = 1, sparse_flag = 2;

std::uint64_t length(std::uint64_t header, std::uint64_t n,
                     std::uint64_t node_size, std::uint64_t m,
                     std::uint64_t arc_size) {
  const Wide size = Wide(header) + Wide(n) * node_size + Wide(m) * arc_size;
  require(size <= max_file_bytes, "file size exceeds the 1 GiB limit");
  return static_cast<std::uint64_t>(size);
}

struct Reader {
  const std::vector<std::uint8_t>& bytes;
  size_t pos = 0;
  void need(size_t count) const {
    require(count <= bytes.size() - pos, "truncated binary input");
  }
  void magic(const char* expected) {
    need(8);
    require(std::memcmp(bytes.data() + pos, expected, 8) == 0,
            "unrecognized binary magic");
    pos += 8;
  }
  std::uint8_t u8() { need(1); return bytes[pos++]; }
  std::uint32_t u32() {
    need(4);
    std::uint32_t x = 0;
    for (int i = 0; i < 4; ++i) x |= std::uint32_t(bytes[pos++]) << (8 * i);
    return x;
  }
  std::uint64_t u64() {
    need(8);
    std::uint64_t x = 0;
    for (int i = 0; i < 8; ++i) x |= std::uint64_t(bytes[pos++]) << (8 * i);
    return x;
  }
  std::int64_t i64() {
    const std::uint64_t bits = u64();
    std::int64_t x;
    std::memcpy(&x, &bits, sizeof(x));
    return x;
  }
  Key key() {
    need(sizeof(Key));
    Key k;
    std::copy_n(bytes.begin() + pos, k.size(), k.begin());
    pos += k.size();
    return k;
  }
};
struct Writer {
  std::vector<std::uint8_t> bytes;
  void magic(const char* value) { bytes.insert(bytes.end(), value, value + 8); }
  void u8(std::uint8_t x) { bytes.push_back(x); }
  void u32(std::uint32_t x) {
    for (int i = 0; i < 4; ++i) bytes.push_back(std::uint8_t(x >> (8 * i)));
  }
  void u64(std::uint64_t x) {
    for (int i = 0; i < 8; ++i) bytes.push_back(std::uint8_t(x >> (8 * i)));
  }
  void i64(std::int64_t x) {
    std::uint64_t bits;
    std::memcpy(&bits, &x, sizeof(bits));
    u64(bits);
  }
  void key(const Key& k) { bytes.insert(bytes.end(), k.begin(), k.end()); }
};

std::uint64_t mixKeyWord(std::uint64_t x) {
  x ^= x >> 30; x *= UINT64_C(0xbf58476d1ce4e5b9);
  x ^= x >> 27; x *= UINT64_C(0x94d049bb133111eb);
  return x ^ (x >> 31);
}
std::uint64_t hash_key(const Key& key) {
  std::uint64_t prefix = 0;
  for (int b = 0; b < 8; ++b) prefix = (prefix << 8) | key[b];
  return mixKeyWord(prefix);
}
U64 hash_arc(U32 source, U32 target, std::uint8_t kind, const Key& owner) {
  return mixKeyWord((U64(source) << 32) | target) ^
         mixKeyWord(kind) ^ hash_key(owner);
}
template <typename HashAt, typename EqualAt>
void validateUnique(size_t count, HashAt hash_at, EqualAt equal_at) {
  size_t capacity = 2;
  while (capacity < 2 * count + 1) capacity *= 2;
  std::vector<int> slots(capacity, -1);
  for (size_t value = 0; value < count; ++value) {
    size_t i = size_t(hash_at(value)) & (capacity - 1);
    while (slots[i] >= 0) {
      require(!equal_at(slots[i], value), "duplicate semantic identity");
      i = (i + 1) & (capacity - 1);
    }
    slots[i] = int(value);
  }
}

template <typename LessAt>
void validateRegistry(const std::vector<std::uint32_t>& order,
                      size_t count, LessAt less_at) {
  require(order.size() == count, "state registry dimension mismatch");
  for (size_t i = 0; i < count; ++i) {
    require(order[i] < count, "state registry index outside range");
    if (i) require(less_at(order[i - 1], order[i]),
                   "state registry keys are duplicated or unsorted");
  }
}
void validateState(const State& s) {
  dimensions(s.nodes.size(), s.original_arcs);
  require(s.arcs.size() <= s.original_arcs,
          "stored state arc count exceeds original count");
  require(s.sparse || s.arcs.size() == s.original_arcs,
          "full state omits original arcs");
  for (const auto& a : s.arcs) {
    require(a.source < s.nodes.size() && a.target < s.nodes.size(),
            "state arc endpoint outside node range");
    require(a.state >= -1 && a.state <= 1, "state arc has invalid basis state");
    require(!s.sparse || a.state != 1, "sparse state contains a lower arc");
    require(s.legacy_arc_keys ? a.kind == 0 : (a.kind == ordinary_arc || a.kind == gadget_arc),
            "state arc has invalid kind");
    require(s.legacy_arc_keys || a.kind != ordinary_arc || a.identity == Key{},
            "ordinary state arc has a nonzero owner");
  }
  const auto arc_less = [&](size_t left, size_t right) {
    const auto& a = s.arcs[left]; const auto& b = s.arcs[right];
    if (s.legacy_arc_keys) return a.identity < b.identity;
    return std::tie(a.source, a.target, a.kind, a.identity) <
           std::tie(b.source, b.target, b.kind, b.identity);
  };
  if (s.sorted) {
    validateRegistry(s.node_order, s.nodes.size(), [&](size_t a, size_t b) {
      return s.nodes[a].key < s.nodes[b].key;
    });
    validateRegistry(s.arc_order, s.arcs.size(), arc_less);
  } else {
    require(s.node_order.empty() && s.arc_order.empty(),
            "unsorted state unexpectedly has a registry");
    validateUnique(s.nodes.size(), [&](size_t u) { return hash_key(s.nodes[u].key); },
                   [&](size_t a, size_t b) { return s.nodes[a].key == s.nodes[b].key; });
    validateUnique(s.arcs.size(), [&](size_t e) {
      const auto& a = s.arcs[e];
      return s.legacy_arc_keys ? hash_key(a.identity) : hash_arc(a.source, a.target, a.kind, a.identity);
    }, [&](size_t left, size_t right) {
      const auto& a = s.arcs[left]; const auto& b = s.arcs[right];
      if (s.legacy_arc_keys) return a.identity == b.identity;
      return a.source == b.source && a.target == b.target &&
             a.kind == b.kind && a.identity == b.identity;
    });
  }
  std::vector<unsigned char> used(s.arcs.size(), 0);
  std::vector<int> child_count(s.nodes.size(), 0), queue;
  for (size_t u = 0; u < s.nodes.size(); ++u) {
    const auto& n = s.nodes[u];
    if (n.parent == -1 || n.pred == -1) {
      require(n.parent == -1 && n.pred == -1,
              "state artificial predecessor is inconsistent");
      continue;
    }
    require(n.parent >= 0 && std::uint64_t(n.parent) < s.nodes.size() &&
                n.parent != std::int64_t(u) && n.pred >= 0 &&
                std::uint64_t(n.pred) < s.arcs.size(),
            "state tree predecessor outside range");
    const auto& a = s.arcs[n.pred];
    require(a.state == 0 && !used[n.pred] &&
                ((a.source == u && a.target == n.parent) ||
                 (a.target == u && a.source == n.parent)),
            "state tree predecessor or endpoint mismatch");
    used[n.pred] = 1;
    ++child_count[n.parent];
  }
  for (size_t e = 0; e < s.arcs.size(); ++e)
    require((s.arcs[e].state == 0) == bool(used[e]),
            "state basic arc has no unique predecessor");
  for (size_t u = 0; u < s.nodes.size(); ++u)
    if (child_count[u] == 0) queue.push_back(int(u));
  for (size_t i = 0; i < queue.size(); ++i) {
    const auto p = s.nodes[queue[i]].parent;
    if (p >= 0 && --child_count[p] == 0) queue.push_back(int(p));
  }
  require(queue.size() == s.nodes.size(), "state tree contains a cycle");
}

std::vector<std::uint8_t> read_bytes(const std::filesystem::path& path) {
  const auto size = std::filesystem::file_size(path);
  require(size <= max_file_bytes, "binary file exceeds bounded size");
  std::ifstream in(path, std::ios::binary);
  if (!in) throw std::system_error(errno, std::generic_category(), "open basis");
  std::vector<std::uint8_t> bytes(size);
  if (size) in.read(reinterpret_cast<char*>(bytes.data()), std::streamsize(size));
  if (!in || in.peek() != std::char_traits<char>::eof())
    throw std::system_error(EIO, std::generic_category(), "read basis");
  return bytes;
}

State parse_state(const std::vector<std::uint8_t>& bytes) {
  Reader in{bytes}; in.need(8);
  const bool legacy = std::memcmp(bytes.data(), "INCSTA03", 8) == 0;
  in.magic(legacy ? "INCSTA03" : "INCSTA04");
  require(in.u32() == (legacy ? 3 : 4), "unsupported persistent state version");
  const auto flags = in.u32();
  require((flags & ~(sorted_flag | sparse_flag)) == 0,
          "unsupported persistent state flags");
  const auto n = in.u64(), original = in.u64(), k = in.u64();
  dimensions(n, original); require(k <= original, "invalid stored arc count");
  const auto record_bytes = flags & sorted_flag ? sizeof(Key) + 20 : sizeof(Key) + 16;
  require(bytes.size() == length(40, n, record_bytes, k, record_bytes),
          "state file length/count mismatch");
  State s; s.sparse = flags & sparse_flag; s.sorted = flags & sorted_flag;
  s.legacy_arc_keys = legacy;
  s.original_arcs = original;
  s.nodes.resize(n); s.arcs.resize(k);
  if (s.sorted) { s.node_order.resize(n); s.arc_order.resize(k); }
  for (auto& node : s.nodes) {
    node.key = in.key(); node.parent = in.i64(); node.pred = in.i64();
  }
  for (auto& a : s.arcs) {
    a.identity = in.key(); a.source = in.u32(); a.target = in.u32();
    const auto encoded = in.u8(); require(encoded <= 2, "invalid encoded arc state");
    a.state = encoded == 0 ? 1 : encoded == 1 ? 0 : -1;
    a.kind = in.u8();
    require(!legacy || a.kind == 0, "nonzero state reserved byte");
    for (int i = 0; i < 6; ++i) require(in.u8() == 0, "nonzero state reserved byte");
  }
  for (auto& u : s.node_order) u = in.u32();
  for (auto& e : s.arc_order) e = in.u32();
  validateState(s); return s;
}

std::vector<std::uint8_t> serialize_state(const State& s) {
  const auto record_bytes = s.sorted ? sizeof(Key) + 20 : sizeof(Key) + 16;
  Writer out; out.bytes.reserve(length(40, s.nodes.size(), record_bytes,
                                      s.arcs.size(), record_bytes));
  out.magic(s.legacy_arc_keys ? "INCSTA03" : "INCSTA04");
  out.u32(s.legacy_arc_keys ? 3 : 4);
  out.u32((s.sorted ? sorted_flag : 0) | (s.sparse ? sparse_flag : 0));
  out.u64(s.nodes.size()); out.u64(s.original_arcs); out.u64(s.arcs.size());
  for (const auto& n : s.nodes) { out.key(n.key); out.i64(n.parent); out.i64(n.pred); }
  for (const auto& a : s.arcs) {
    out.key(a.identity); out.u32(a.source); out.u32(a.target);
    out.u8(a.state == 1 ? 0 : a.state == 0 ? 1 : 2);
    out.u8(s.legacy_arc_keys ? 0 : a.kind);
    for (int i = 0; i < 6; ++i) out.u8(0);
  }
  for (auto u : s.node_order) out.u32(u);
  for (auto e : s.arc_order) out.u32(e);
  return std::move(out.bytes);
}

void write_bytes(const std::filesystem::path& path,
                 const std::vector<std::uint8_t>& bytes) {
  std::ofstream output;
  output.exceptions(std::ios::failbit | std::ios::badbit);
  output.open(path, std::ios::binary | std::ios::trunc);
  output.write(reinterpret_cast<const char*>(bytes.data()), std::streamsize(bytes.size()));
  output.close();
}

}  // namespace metric_backend

extern "C" metric_basis_status load_metric_basis(const char *path, metric_basis **out) {
    if (!path || !out || *out) return METRIC_BASIS_INVALID;
    try {
        auto state = metric_backend::parse_state(metric_backend::read_bytes(path));
        auto owner = new metric_basis{std::move(state)};
        *out = owner;
        return METRIC_BASIS_OK;
    } catch (const std::bad_alloc &) { return METRIC_BASIS_NO_MEMORY;
    } catch (const std::system_error &) { return METRIC_BASIS_IO_ERROR;
    } catch (...) { return METRIC_BASIS_INVALID; }
}

extern "C" metric_basis_status save_metric_basis(const char *path, const metric_basis *basis) {
    if (!path || !basis) return METRIC_BASIS_INVALID;
    try {
        metric_backend::write_bytes(path, metric_backend::serialize_state(basis->state));
        return METRIC_BASIS_OK;
    } catch (const std::bad_alloc &) { return METRIC_BASIS_NO_MEMORY;
    } catch (const std::system_error &) { return METRIC_BASIS_IO_ERROR;
    } catch (...) { return METRIC_BASIS_INVALID; }
}
extern "C" void free_metric_basis(metric_basis *basis) { delete basis; }

extern "C" metric_basis_status encode_metric_basis(const metric_basis *basis,
    unsigned char **bytes, size_t *size) {
    if (!basis || !bytes || *bytes || !size) return METRIC_BASIS_INVALID;
    try {
        const auto encoded = metric_backend::serialize_state(basis->state);
        auto *copy = static_cast<unsigned char *>(std::malloc(encoded.size()));
        if (!copy) return METRIC_BASIS_NO_MEMORY;
        std::memcpy(copy, encoded.data(), encoded.size());
        *bytes = copy;
        *size = encoded.size();
        return METRIC_BASIS_OK;
    } catch (const std::bad_alloc &) { return METRIC_BASIS_NO_MEMORY;
    } catch (...) { return METRIC_BASIS_INVALID; }
}

extern "C" metric_basis_status decode_metric_basis(const unsigned char *bytes,
    size_t size, metric_basis **out) {
    if (!bytes || !out || *out || size > metric_backend::max_file_bytes)
        return METRIC_BASIS_INVALID;
    try {
        auto state = metric_backend::parse_state(std::vector<std::uint8_t>(bytes, bytes + size));
        *out = new metric_basis{std::move(state)};
        return METRIC_BASIS_OK;
    } catch (const std::bad_alloc &) { return METRIC_BASIS_NO_MEMORY;
    } catch (...) { return METRIC_BASIS_INVALID; }
}
