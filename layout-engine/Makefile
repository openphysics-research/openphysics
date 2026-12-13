# Graph layout engine: host build and tests.
#
#   make            build/layout-native, with the host C and C++ compilers
#   make test       module, solver and transport tests, then an executable smoke
#   make sanitize   the module tests again under AddressSanitizer and UBSan
#   make clean      remove build/
#
# Release artifacts are cross-built by ../tools/release/build-layout.py, which
# reads TRANSPORT_SOURCES, RETAINED_PIPELINE, METRIC_SOURCES and METRIC_FLAGS
# from this file.

CFLAGS ?= -std=c11 -O2 -g -Wall -Wextra -Wpedantic -Wconversion
CXXFLAGS ?= -std=c++17 -O2 -g -Wall -Wextra -Wpedantic
LDLIBS ?= -lm
SANITIZE_FLAGS ?= -O1 -fno-omit-frame-pointer -fsanitize=address,undefined
BUILD ?= build

# Floating-point contraction is off on every target, as in the release build,
# so a host build computes what the packaged engines compute.
FP_FLAGS = -ffp-contract=off

# The pinned LEMON 1.3.1 header closure. The solver's modified network-simplex
# header and xxHash are vendored under solver/include/.
LEMON ?= ../tools/release/layout-inputs/lemon-1.3.1
SOLVER_INCLUDES = -Iheaders -Isolver/include -isystem $(LEMON)/include

# --- Sources ----------------------------------------------------------------

ANALYSIS = src/data_structures.c src/scc.c src/rank_relation.c
PARAMETERS = src/layout_parameters.c
PARTITION = src/graph_partition.c
QUOTIENT = src/graph_quotient.c
LAYOUT = src/layout_hierarchy.c
LAYOUT_HISTORY = src/layout_changes.c src/layout_history.c

ASSIGNMENT = src/local_assignment.c
LINEAR_ASSIGNMENT = src/linear_assignment.c src/level_problem.c
SIMPLEX = src/network_simplex.c src/network_simplex_equalities.c
SIMPLEX_ASSIGNMENT = src/simplex_assignment.c
HIERARCHICAL_ASSIGNMENT = src/start_order_dirt.c src/hierarchical_assignment.c src/level_composition.c
LEVEL_PIPELINE = $(HIERARCHICAL_ASSIGNMENT) $(SIMPLEX_ASSIGNMENT) $(SIMPLEX) $(LINEAR_ASSIGNMENT) $(ASSIGNMENT) $(PARAMETERS)

ORDERING = src/ordering.c
PREPARE_ORDERING = src/prepare_ordering.c
ORDERING_FEASIBILITY = src/ordering_constraints.c src/ordering_feasibility.c
SEARCH = src/ordering_search.c
PREFERENCES = src/ordering_preferences.c
EXACT = src/ordering_exact.c
FORSTER = src/ordering_forster.c
POLICY = src/ordering_policy.c
SPANS = src/ordering_spans.c src/ordering_span_crossings.c
ORDERING_PIPELINE = $(SEARCH) $(PREPARE_ORDERING) $(ORDERING) $(ORDERING_FEASIBILITY)

TIMING = src/timing.c
PASSAGES = src/passage_graph.c src/passage_routes.c src/passage_wire_order.c src/passage_subdivision.c src/passage_shape.c src/passage_rectangles.c src/passage_coordinates.c

# The complete retained pipeline: every C source of the engine behind the transport.
RETAINED_PIPELINE = $(sort src/layout_pipeline.c src/ordering_retained.c $(LAYOUT_HISTORY) $(PASSAGES) $(TIMING) $(SPANS) $(POLICY) $(FORSTER) $(EXACT) $(PREFERENCES) $(SEARCH) $(PREPARE_ORDERING) $(ORDERING) $(ORDERING_FEASIBILITY) $(LEVEL_PIPELINE) $(ANALYSIS) $(PARTITION) $(QUOTIENT) $(LAYOUT))

# Binary request in, complete generation out; `transport/main.c` is the executable.
TRANSPORT_SOURCES = transport/binary.c transport/request.c transport/display.c transport/checkpoint.c transport/generation.c transport/files.c

# The metric solver and identity adapter are C++; everything else is C.
METRIC_SOURCES = solver/metric_solver.cc solver/metric_flow.cc solver/metric_basis.cc solver/passage_identity.cc
METRIC_FLAGS = -DNDEBUG

HEADERS = $(wildcard headers/*.h transport/*.h tests/*.h) src/network_simplex_internal.h
METRIC_HEADERS = $(wildcard solver/*.hpp solver/include/*.h solver/include/lemon/*.h)

# --- Engine objects and executable ------------------------------------------

objects = $(patsubst %,$(BUILD)/obj/%.o,$(basename $(1)))

ENGINE_OBJECTS = $(call objects,$(TRANSPORT_SOURCES) $(RETAINED_PIPELINE))
METRIC_OBJECTS = $(call objects,$(METRIC_SOURCES))

.PHONY: all test test-modules test-solver test-transport smoke sanitize clean
all: $(BUILD)/layout-native

$(BUILD):
	mkdir -p $@

# Test translation units keep their assertions. These rules precede the
# general ones so that every Make version selects them for tests/.
$(BUILD)/obj/tests/%.o: tests/%.c $(HEADERS)
	@mkdir -p $(@D)
	$(CC) $(CPPFLAGS) $(CFLAGS) $(FP_FLAGS) -UNDEBUG -c $< -o $@

$(BUILD)/obj/tests/%.o: tests/%.cc $(HEADERS) $(METRIC_HEADERS)
	@mkdir -p $(@D)
	$(CXX) $(CPPFLAGS) $(CXXFLAGS) $(FP_FLAGS) $(METRIC_FLAGS) -UNDEBUG $(SOLVER_INCLUDES) -c $< -o $@

$(BUILD)/obj/%.o: %.c $(HEADERS)
	@mkdir -p $(@D)
	$(CC) $(CPPFLAGS) $(CFLAGS) $(FP_FLAGS) -c $< -o $@

$(BUILD)/obj/%.o: %.cc $(HEADERS) $(METRIC_HEADERS)
	@mkdir -p $(@D)
	$(CXX) $(CPPFLAGS) $(CXXFLAGS) $(FP_FLAGS) $(METRIC_FLAGS) $(SOLVER_INCLUDES) -c $< -o $@

$(BUILD)/layout-native: $(ENGINE_OBJECTS) $(BUILD)/obj/transport/main.o $(METRIC_OBJECTS)
	$(CXX) $^ $(LDFLAGS) $(LDLIBS) -o $@

# --- Module tests -----------------------------------------------------------

# $(call unit_test,name,sources) declares build/<name>.test and its sanitizer
# twin from tests/<name>.test.c and the listed sources.
define unit_test
$$(BUILD)/$(1).test: tests/$(1).test.c $(2) $$(HEADERS) | $$(BUILD)
	$$(CC) $$(CPPFLAGS) $$(CFLAGS) $$(FP_FLAGS) -UNDEBUG $$< $(2) $$(LDFLAGS) $$(LDLIBS) -o $$@
$$(BUILD)/$(1).sanitize: tests/$(1).test.c $(2) $$(HEADERS) | $$(BUILD)
	$$(CC) $$(CPPFLAGS) $$(CFLAGS) $$(FP_FLAGS) -UNDEBUG $$(SANITIZE_FLAGS) $$< $(2) $$(LDFLAGS) $$(LDLIBS) -o $$@
UNIT_TESTS += $(1)
endef

HIERARCHY = $(LAYOUT) $(QUOTIENT) $(PARTITION) src/scc.c
LEVELS = $(HIERARCHICAL_ASSIGNMENT) $(SIMPLEX_ASSIGNMENT) $(SIMPLEX) $(LINEAR_ASSIGNMENT) $(ASSIGNMENT) $(HIERARCHY)
HISTORY = $(LAYOUT_HISTORY) $(LEVEL_PIPELINE) $(HIERARCHY)
SPAN_TEST = $(SPANS) $(POLICY) $(FORSTER) $(EXACT) $(PREFERENCES) src/scc.c $(ORDERING_PIPELINE)
PASSAGE_TEST = $(PASSAGES) $(SIMPLEX) src/level_problem.c

$(eval $(call unit_test,graph_analysis,tests/fixtures.c $(ANALYSIS)))
$(eval $(call unit_test,graph_partition,$(PARTITION)))
$(eval $(call unit_test,graph_quotient,$(QUOTIENT) $(PARTITION) src/scc.c))
$(eval $(call unit_test,layout_hierarchy,$(HIERARCHY)))
$(eval $(call unit_test,layout_parameters,$(PARAMETERS)))
$(eval $(call unit_test,search_parameter_defaults,$(PARAMETERS) $(ORDERING_PIPELINE) $(PREFERENCES) $(EXACT) $(FORSTER) src/scc.c src/ordering_policy.c))

$(eval $(call unit_test,local_assignment,$(ASSIGNMENT) $(HIERARCHY)))
$(eval $(call unit_test,linear_assignment,$(LINEAR_ASSIGNMENT) $(ASSIGNMENT)))
$(eval $(call unit_test,network_simplex,$(SIMPLEX) $(LINEAR_ASSIGNMENT) $(ASSIGNMENT)))
$(eval $(call unit_test,simplex_assignment,$(SIMPLEX_ASSIGNMENT) $(SIMPLEX) $(LINEAR_ASSIGNMENT) $(ASSIGNMENT)))
$(eval $(call unit_test,hierarchical_assignment,$(LEVELS)))
$(eval $(call unit_test,incremental_assignment,$(LEVELS)))
$(eval $(call unit_test,start_order_assignment,$(SIMPLEX_ASSIGNMENT) $(SIMPLEX) $(LINEAR_ASSIGNMENT) $(ASSIGNMENT) $(PARAMETERS)))
$(eval $(call unit_test,start_order_hierarchy,$(LEVELS)))
$(eval $(call unit_test,start_order_dirt,$(HISTORY)))
$(eval $(call unit_test,layout_history,$(HISTORY)))

$(eval $(call unit_test,ordering_preferences,$(PREFERENCES) src/scc.c))
$(eval $(call unit_test,ordering_exact,$(EXACT) $(PREFERENCES) src/scc.c))
$(eval $(call unit_test,ordering_forster,$(FORSTER) $(EXACT) $(PREFERENCES) src/scc.c))
$(eval $(call unit_test,ordering_span_crossings,$(SPAN_TEST)))
$(eval $(call unit_test,ordering_spans,$(SPAN_TEST)))
$(eval $(call unit_test,ordering_endpoint_spans,$(SPAN_TEST)))

$(eval $(call unit_test,passage_graph,src/passage_graph.c))
$(eval $(call unit_test,passage_routes,src/passage_routes.c src/passage_wire_order.c))
$(eval $(call unit_test,passage_shape,src/passage_subdivision.c src/passage_shape.c src/passage_rectangles.c $(SIMPLEX) src/level_problem.c))
$(eval $(call unit_test,passage_coordinates,src/passage_coordinates.c $(SIMPLEX) src/level_problem.c))
$(eval $(call unit_test,passage_compatibility,$(PASSAGE_TEST)))

$(eval $(call unit_test,horizontal_history,$(RETAINED_PIPELINE)))
$(eval $(call unit_test,layout_pipeline,tests/fixtures.c $(RETAINED_PIPELINE)))

test-modules: $(UNIT_TESTS:%=$(BUILD)/%.test)
	@set -e; for name in $(UNIT_TESTS); do echo "$(BUILD)/$$name.test"; $(BUILD)/$$name.test; done

sanitize: $(UNIT_TESTS:%=$(BUILD)/%.sanitize)
	@set -e; for name in $(UNIT_TESTS); do echo "$(BUILD)/$$name.sanitize"; $(BUILD)/$$name.sanitize; done

# --- Solver and transport tests ---------------------------------------------

$(BUILD)/metric_identity.test: $(BUILD)/obj/tests/metric_identity.test.o $(BUILD)/obj/solver/passage_identity.o $(call objects,$(PASSAGE_TEST))
	$(CXX) $^ $(LDFLAGS) $(LDLIBS) -o $@

$(BUILD)/metric_solver.test: $(BUILD)/obj/tests/metric_solver.test.o $(METRIC_OBJECTS) $(call objects,$(SIMPLEX) src/level_problem.c)
	$(CXX) $^ $(LDFLAGS) $(LDLIBS) -o $@

$(BUILD)/layout_transport.test: $(BUILD)/obj/tests/layout_transport.test.o $(ENGINE_OBJECTS) $(METRIC_OBJECTS)
	$(CXX) $^ $(LDFLAGS) $(LDLIBS) -o $@

test-solver: $(BUILD)/metric_identity.test $(BUILD)/metric_solver.test
	$(BUILD)/metric_identity.test
	$(BUILD)/metric_solver.test

test-transport: $(BUILD)/layout_transport.test
	$(BUILD)/layout_transport.test

# The executable's three commands on the empty request it emits itself.
smoke: $(BUILD)/layout-native
	$(BUILD)/layout-native defaults $(BUILD)/smoke.request
	$(BUILD)/layout-native run $(BUILD)/smoke.request $(BUILD)/smoke.work
	$(BUILD)/layout-native roundtrip $(BUILD)/smoke.work $(BUILD)/smoke.copy
	cmp $(BUILD)/smoke.work $(BUILD)/smoke.copy

test: test-modules test-solver test-transport smoke

clean:
	rm -rf $(BUILD)
