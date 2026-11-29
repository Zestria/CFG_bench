#define _POSIX_C_SOURCE 200809L

#include "experiment.h"
#include "registry.h"
#include <errno.h>
#include <inttypes.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

enum {
    BASELINE_ROUNDS = 10,
    COLD_BASELINE_ROUNDS = 5,
    ALL_PAIRS_QUERIES = 20,
    ALL_PAIRS_LOSSES = 5,
    ALL_PAIRS_FUTILITY_WINS = ALL_PAIRS_QUERIES - ALL_PAIRS_LOSSES + 1
};

static bool parse_uint64(const char *text, uint64_t *value) {
    if (text == NULL || *text == '\0' || text[strspn(text, "0123456789")] != '\0') {
        return false;
    }
    errno = 0;
    uintmax_t number = strtoumax(text, NULL, 10);
    if (errno != 0 || number > UINT64_MAX) {
        return false;
    }
    *value = (uint64_t)number;
    return true;
}

static uint64_t random_index(uint64_t *seed, uint64_t bound) {
    // Reject the short first bin so each index has the same probability.
    uint64_t threshold = -bound % bound;
    for (;;) {
        // SplitMix64 provides a reproducible 64-bit stream.
        *seed += UINT64_C(0x9e3779b97f4a7c15);
        uint64_t value = *seed;
        value = (value ^ (value >> 30)) * UINT64_C(0xbf58476d1ce4e5b9);
        value = (value ^ (value >> 27)) * UINT64_C(0x94d049bb133111eb);
        value ^= value >> 31;
        if (value >= threshold) {
            return value % bound;
        }
    }
}

static GrB_Info check_destinations(const AdapterMethods *adapter, GrB_Vector *reference) {
    GrB_Vector actual = NULL;
    GrB_Info status = adapter->take_destinations(&actual);
    if (status == GrB_SUCCESS) {
        if (*reference == NULL) {
            *reference = actual;
            return GrB_SUCCESS;
        }
        bool equal = false;
        char msg[LAGRAPH_MSG_LEN];
        status = LAGraph_Vector_IsEqual(&equal, *reference, actual, msg);
        if (status == GrB_SUCCESS && !equal) {
            fprintf(stderr, "Reachable destination sets differ\n");
            status = GrB_INVALID_VALUE;
        }
    }
    GrB_Vector_free(&actual);
    return status;
}

static GrB_Info measure_round(const AdapterMethods *adapter, uint64_t *elapsed, GrB_Vector *reference) {
    GrB_Info status = adapter->init_outputs();
    if (status != GrB_SUCCESS) {
        return status;
    }

    struct timespec start, end;
    if (elapsed != NULL && clock_gettime(CLOCK_MONOTONIC, &start) != 0) {
        perror("clock_gettime");
        status = GrB_PANIC;
    } else {
        status = adapter->run();
    }
    if (status == GrB_SUCCESS) {
        status = adapter->wait_outputs();
    }
    if (status == GrB_SUCCESS && elapsed != NULL) {
        if (clock_gettime(CLOCK_MONOTONIC, &end) != 0) {
            perror("clock_gettime");
            status = GrB_PANIC;
        } else {
            uint64_t seconds = (uint64_t)(end.tv_sec - start.tv_sec);
            *elapsed = seconds * UINT64_C(1000000000) + (uint64_t)end.tv_nsec - (uint64_t)start.tv_nsec;
        }
    }
    if (status == GrB_SUCCESS && reference != NULL) {
        status = check_destinations(adapter, reference);
    }

    GrB_Info cleanup = adapter->free_outputs();
    return status == GrB_SUCCESS ? cleanup : status;
}

static GrB_Info measure_algorithm(const AdapterMethods *adapter, const GrB_Index *sources, size_t count,
                                  uint64_t *elapsed, GrB_Vector *reference, bool warmup, bool check_warmup) {
    GrB_Info status = adapter->set_sources(sources, count);
    if (status == GrB_SUCCESS && warmup) {
        status = measure_round(adapter, NULL, check_warmup ? reference : NULL);
    }
    if (status == GrB_SUCCESS) {
        status = measure_round(adapter, elapsed, reference);
    }
    return status;
}

static GrB_Info measure_pairs(FILE *output, const AdapterMethods *cfl, const AdapterMethods *rsm,
                              const GrB_Index *samples, size_t source_size, size_t chunks, uint64_t baseline_twice_ns,
                              size_t stop_at_wins, bool cold) {
    bool all_pairs = cfl == NULL;
    size_t stop_at_losses = ALL_PAIRS_QUERIES - stop_at_wins + 1;
    fputs(all_pairs ? "query,sources,cfl_median_twice_ns,rsm_ns_1\n" : "query,sources,cfl_ns_1,rsm_ns_1\n", output);
    size_t wins = 0;
    for (size_t i = 0; i < chunks; i++) {
        const GrB_Index *sources = samples + i * source_size;
        GrB_Vector reference = NULL;
        uint64_t cfl_time = baseline_twice_ns;
        uint64_t rsm_ns;
        GrB_Info status = GrB_SUCCESS;
        if (!all_pairs) {
            status = measure_algorithm(cfl, sources, source_size, &cfl_time, &reference, !cold, false);
        }
        if (status == GrB_SUCCESS) {
            GrB_Vector *destinations = all_pairs && cold ? NULL : &reference;
            status = measure_algorithm(rsm, sources, source_size, &rsm_ns, destinations, !cold, all_pairs);
        }
        GrB_Vector_free(&reference);
        if (status != GrB_SUCCESS) {
            fprintf(stderr, "Experiment query %zu failed\n", i + 1);
            return status;
        }

        fprintf(output, "%zu,\"%" PRIu64, i + 1, (uint64_t)sources[0]);
        for (size_t j = 1; j < source_size; j++) {
            fprintf(output, " %" PRIu64, (uint64_t)sources[j]);
        }
        fprintf(output, "\",%" PRIu64 ",%" PRIu64 "\n", cfl_time, rsm_ns);
        if (fflush(output) != 0 || ferror(output)) {
            perror("Writing experiment results");
            return GrB_PANIC;
        }
        // For integer RSM times, less than the exact median is equivalent to less than its ceiling.
        uint64_t cfl_limit = all_pairs ? baseline_twice_ns / 2 + baseline_twice_ns % 2 : cfl_time;
        wins += rsm_ns < cfl_limit;
        if (all_pairs && !cold && (i + 1 - wins == stop_at_losses || wins == stop_at_wins)) {
            break;
        }
    }
    return GrB_SUCCESS;
}

// Takes ownership of parsed. The sample array is independent of the parsed pool.
static GrB_Info run_point(FILE *output, ParserResult parsed, const GrB_Index *samples, size_t source_size,
                          size_t chunks, const ExperimentArgs *args, uint64_t baseline_twice_ns, size_t stop_at_wins) {
    bool all_pairs = args->all_pairs;
    const AlgorithmEntry *cfl = registry_find("CFL_multsrc_adv");
    const AlgorithmEntry *rsm = registry_find("CFL_CFPQ_RSM");
    AdapterMethods cfl_adapter = cfl->get_methods();
    AdapterMethods rsm_adapter = rsm->get_methods();
    AlgorithmOptions cfl_options = {.optimizations = OPT_EMPTY | OPT_FORMAT | OPT_LAZY | OPT_BLOCK,
                                    .use_start_nodes = true};
    AlgorithmOptions rsm_options = {.batch_terminal_transitions =
                                        args->batch_terminal_transitions || (!all_pairs && !args->cold),
                                    .use_start_nodes = true};

    // GraphBLAS is initialized once for both adapters. Each prepares its own matrices.
    const AdapterMethods *initializer = all_pairs ? &rsm_adapter : &cfl_adapter;
    GrB_Info status = initializer->setup();
    if (status != GrB_SUCCESS) {
        free_parser_result(&parsed);
        return status;
    }
    ParserResult input = parsed;
    input.start_nodes = NULL;
    input.start_nodes_count = 0;
    if (!all_pairs) {
        status = cfl->prepare(&cfl_adapter, &input, &cfl_options);
    }
    if (status == GrB_SUCCESS) {
        status = rsm->prepare(&rsm_adapter, &input, &rsm_options);
    }
    free_parser_result(&parsed);

    if (status == GrB_SUCCESS) {
        status = measure_pairs(output, all_pairs ? NULL : &cfl_adapter, &rsm_adapter, samples, source_size, chunks,
                               baseline_twice_ns, stop_at_wins, args->cold);
    }
    GrB_Info cfl_cleanup = all_pairs ? GrB_SUCCESS : cfl_adapter.cleanup();
    GrB_Info rsm_cleanup = rsm_adapter.cleanup();
    GrB_Info teardown = initializer->teardown();
    if (status != GrB_SUCCESS) {
        return status;
    }
    if (cfl_cleanup != GrB_SUCCESS) {
        return cfl_cleanup;
    }
    return rsm_cleanup == GrB_SUCCESS ? teardown : rsm_cleanup;
}

// Takes ownership of parsed.
static GrB_Info run_baseline(FILE *output, ParserResult parsed, bool cold) {
    const AlgorithmEntry *cfl = registry_find("CFL_adv");
    AdapterMethods adapter = cfl->get_methods();
    AlgorithmOptions options = {.optimizations = OPT_EMPTY | OPT_FORMAT | OPT_LAZY | OPT_BLOCK};

    GrB_Info status = adapter.setup();
    if (status != GrB_SUCCESS) {
        free_parser_result(&parsed);
        return status;
    }
    status = cfl->prepare(&adapter, &parsed, &options);
    free_parser_result(&parsed);
    if (status == GrB_SUCCESS && !cold) {
        status = measure_round(&adapter, NULL, NULL);
    }
    fputs("round,cfl_ns\n", output);
    int rounds = cold ? COLD_BASELINE_ROUNDS : BASELINE_ROUNDS;
    for (int i = 1; i <= rounds && status == GrB_SUCCESS; i++) {
        uint64_t elapsed;
        status = measure_round(&adapter, &elapsed, NULL);
        if (status == GrB_SUCCESS && fprintf(output, "%d,%" PRIu64 "\n", i, elapsed) < 0) {
            perror("Writing CFL baseline");
            status = GrB_PANIC;
        }
    }
    GrB_Info cleanup = adapter.cleanup();
    GrB_Info teardown = adapter.teardown();
    if (status != GrB_SUCCESS) {
        return status;
    }
    return cleanup == GrB_SUCCESS ? teardown : cleanup;
}

static GrB_Index *sample_sources(const ParserResult *parsed, size_t source_size, size_t chunks, uint64_t seed) {
    if (parsed->start_nodes_count == 0 || source_size > parsed->graph.node_count) {
        fprintf(stderr, "Expected a nonempty pool and a source size no larger than the graph\n");
        return NULL;
    }
    for (size_t i = 0; i < parsed->start_nodes_count; i++) {
        if (parsed->start_nodes[i] >= parsed->graph.node_count ||
            (i > 0 && parsed->start_nodes[i - 1] >= parsed->start_nodes[i])) {
            fprintf(stderr, "Expected strictly increasing pool vertices within the graph\n");
            return NULL;
        }
    }

    size_t sample_count = chunks * source_size;
    GrB_Index *samples = malloc(sample_count * sizeof(*samples));
    if (samples == NULL) {
        perror("Allocating experiment sources");
        return NULL;
    }
    for (size_t i = 0; i < sample_count; i++) {
        samples[i] = parsed->start_nodes[random_index(&seed, parsed->start_nodes_count)];
    }
    return samples;
}

int run_experiment(char *config_path, const ExperimentArgs *args) {
    if (config_path == NULL || args->results_file == NULL) {
        fprintf(stderr, "Experiments require -c and --results-file\n");
        return EXIT_FAILURE;
    }
    uint64_t source_size = 0, chunks = 0, seed = 0, baseline_twice_ns = 0;
    uint64_t stop_at_wins = ALL_PAIRS_FUTILITY_WINS;
    if (args->all_pairs_baseline) {
        if (args->all_pairs || args->source_size || args->chunks || args->seed || args->cfl_median_twice_ns ||
            args->stop_at_wins) {
            fprintf(stderr, "--all-pairs-baseline uses only -c and --results-file\n");
            return EXIT_FAILURE;
        }
    } else if (!parse_uint64(args->source_size, &source_size) || !parse_uint64(args->chunks, &chunks) ||
               !parse_uint64(args->seed, &seed) || source_size == 0 || source_size > INT32_MAX || chunks == 0 ||
               chunks > SIZE_MAX / sizeof(GrB_Index) / source_size) {
        fprintf(stderr, "Source experiments require --source-size, --chunks and --seed with a valid sample size\n");
        return EXIT_FAILURE;
    }
    if (args->all_pairs &&
        (!parse_uint64(args->cfl_median_twice_ns, &baseline_twice_ns) || chunks > ALL_PAIRS_QUERIES)) {
        fprintf(stderr, "--all-pairs requires --cfl-median-twice-ns and at most %d queries per point\n",
                ALL_PAIRS_QUERIES);
        return EXIT_FAILURE;
    }
    if (!args->all_pairs && (args->cfl_median_twice_ns != NULL || args->stop_at_wins != NULL)) {
        fprintf(stderr, "--cfl-median-twice-ns and --stop-at-wins require --all-pairs\n");
        return EXIT_FAILURE;
    }
    if (args->cold && args->stop_at_wins != NULL) {
        fprintf(stderr, "--cold-experiment measures the full batch of queries\n");
        return EXIT_FAILURE;
    }
    if (args->stop_at_wins != NULL &&
        (!parse_uint64(args->stop_at_wins, &stop_at_wins) || stop_at_wins == 0 || stop_at_wins > ALL_PAIRS_QUERIES)) {
        fprintf(stderr, "--stop-at-wins must be between 1 and %d\n", ALL_PAIRS_QUERIES);
        return EXIT_FAILURE;
    }

    char *config_text;
    size_t count;
    config_row *configs = get_configs_from_file(config_path, &count, &config_text);
    if (count != 1 || (!args->all_pairs_baseline && configs[0].start_nodes_path == NULL)) {
        fprintf(stderr,
                "--experiment requires one config row, with an eligible pool in column four for source queries\n");
        free(configs);
        free(config_text);
        return EXIT_FAILURE;
    }
    if (args->all_pairs_baseline) {
        configs[0].start_nodes_path = NULL;
    }
    ParserResult parsed = parser(configs[0], false);
    free(configs);
    free(config_text);

    GrB_Index *samples = NULL;
    if (!args->all_pairs_baseline) {
        samples = sample_sources(&parsed, (size_t)source_size, (size_t)chunks, seed);
        if (samples == NULL) {
            free_parser_result(&parsed);
            return EXIT_FAILURE;
        }
    }

    FILE *output = fopen(args->results_file, "wx");
    if (output == NULL) {
        perror(args->results_file);
        free(samples);
        free_parser_result(&parsed);
        return EXIT_FAILURE;
    }
    GrB_Info status = args->all_pairs_baseline ? run_baseline(output, parsed, args->cold)
                                               : run_point(output, parsed, samples, (size_t)source_size, (size_t)chunks,
                                                           args, baseline_twice_ns, (size_t)stop_at_wins);
    free(samples);
    if (fclose(output) != 0) {
        perror(args->results_file);
        return EXIT_FAILURE;
    }
    if (status != GrB_SUCCESS) {
        fprintf(stderr, "Experiment failed with GraphBLAS status %d\n", status);
        return EXIT_FAILURE;
    }
    return EXIT_SUCCESS;
}
