#define _POSIX_C_SOURCE 200809L

#include "experiment.h"
#include "memory.h"
#include "registry.h"
#include <errno.h>
#include <inttypes.h>
#include <limits.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

static bool parse_uint(const char *text, uintmax_t *value) {
    if (text == NULL || *text == '\0' || text[strspn(text, "0123456789")] != '\0') {
        return false;
    }
    errno = 0;
    *value = strtoumax(text, NULL, 10);
    return errno == 0;
}

static GrB_Info check_destinations(const AdapterMethods *adapter, GrB_Vector *reference) {
    GrB_Vector actual = NULL;
    GrB_Info status = adapter->take_destinations(&actual);
    if (status == GrB_SUCCESS && *reference == NULL) {
        *reference = actual;
        return GrB_SUCCESS;
    }
    if (status == GrB_SUCCESS) {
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

static GrB_Info measure_run(const AdapterMethods *adapter, uint64_t *elapsed, ssize_t *peak, GrB_Vector *reference) {
    GrB_Info status = adapter->init_outputs();
    if (status != GrB_SUCCESS) {
        return status;
    }

    struct timespec start, end;
    if (mem_peak_reset() != 0 || clock_gettime(CLOCK_MONOTONIC, &start) != 0) {
        status = GrB_PANIC;
    } else {
        status = adapter->run();
        if (clock_gettime(CLOCK_MONOTONIC, &end) != 0) {
            status = GrB_PANIC;
        }
    }
    if (status == GrB_SUCCESS) {
        *elapsed = (uint64_t)(end.tv_sec - start.tv_sec) * UINT64_C(1000000000) + (uint64_t)end.tv_nsec -
                   (uint64_t)start.tv_nsec;
        *peak = mem_get_peak_kb();
        if (*peak <= 0) {
            fprintf(stderr, "Failed to read peak RSS\n");
            status = GrB_PANIC;
        }
    }
    if (status == GrB_SUCCESS) {
        status = adapter->wait_outputs();
    }
    if (status == GrB_SUCCESS && reference != NULL) {
        status = check_destinations(adapter, reference);
    }
    GrB_Info cleanup = adapter->free_outputs();
    return status == GrB_SUCCESS ? cleanup : status;
}

static bool valid_pool(const ParserResult *parsed, size_t size) {
    if (size > parsed->start_nodes_count || parsed->start_nodes_count > (uint64_t)RAND_MAX + 1) {
        return false;
    }
    for (size_t i = 0; i < parsed->start_nodes_count; i++) {
        if (parsed->start_nodes[i] >= parsed->graph.node_count ||
            (i > 0 && parsed->start_nodes[i - 1] >= parsed->start_nodes[i])) {
            return false;
        }
    }
    return true;
}

// Check the binomial coefficient without overflowing when only a lower bound is needed.
static bool enough_subsets(size_t pool_size, size_t size, size_t queries) {
    size_t k = size < pool_size - size ? size : pool_size - size;
    size_t combinations = 1;
    for (size_t i = 1; i <= k && combinations < queries; i++) {
        size_t factor = pool_size - i + 1;
        size_t whole = combinations / i;
        if (whole > (queries - 1) / factor) {
            return true;
        }
        size_t product = whole * factor;
        uint64_t remainder = (uint64_t)(combinations % i) * factor / i;
        if (remainder >= queries - product) {
            return true;
        }
        combinations = product + (size_t)remainder;
    }
    return combinations >= queries;
}

static void shuffle_prefix(GrB_Index *pool, size_t pool_size, size_t size, unsigned int *seed) {
    uint64_t range = (uint64_t)RAND_MAX + 1;
    for (size_t i = 0; i < size; i++) {
        size_t remaining = pool_size - i;
        uint64_t limit = range - range % remaining;
        unsigned int draw;
        do {
            draw = (unsigned int)rand_r(seed);
        } while (draw >= limit);
        size_t j = i + draw % remaining;
        GrB_Index swap = pool[i];
        pool[i] = pool[j];
        pool[j] = swap;
    }
}

typedef struct {
    uint64_t hash;
    size_t attempt;
} QuerySignature;

// Hash the set independently of the order of its vertices.
static uint64_t sources_hash(const GrB_Index *sources, size_t size) {
    uint64_t hash = 0;
    for (size_t i = 0; i < size; i++) {
        uint64_t value = sources[i] + UINT64_C(0x9e3779b97f4a7c15);
        value = (value ^ (value >> 30)) * UINT64_C(0xbf58476d1ce4e5b9);
        value = (value ^ (value >> 27)) * UINT64_C(0x94d049bb133111eb);
        hash += value ^ (value >> 31);
    }
    return hash;
}

static int compare_indices(const void *left, const void *right) {
    GrB_Index a = *(const GrB_Index *)left;
    GrB_Index b = *(const GrB_Index *)right;
    return (a > b) - (a < b);
}

// Reconstruct a previous candidate only on a hash match. The input pool started sorted.
static GrB_Info same_sources(const GrB_Index *pool, size_t pool_size, size_t size, unsigned int initial_seed,
                             size_t attempt, bool *equal) {
    GrB_Index *replay = malloc(pool_size * sizeof(*replay));
    if (replay == NULL) {
        return GrB_OUT_OF_MEMORY;
    }
    memcpy(replay, pool, pool_size * sizeof(*replay));
    qsort(replay, pool_size, sizeof(*replay), compare_indices);
    for (size_t i = 0; i < attempt; i++) {
        shuffle_prefix(replay, pool_size, size, &initial_seed);
    }
    qsort(replay, size, sizeof(*replay), compare_indices);
    *equal = true;
    for (size_t i = 0; i < size; i++) {
        if (bsearch(&pool[i], replay, size, sizeof(*replay), compare_indices) == NULL) {
            *equal = false;
            break;
        }
    }
    free(replay);
    return GrB_SUCCESS;
}

static GrB_Info sample_sources(GrB_Index *pool, size_t pool_size, size_t size, QuerySignature *history, size_t query,
                               size_t *attempt, unsigned int initial_seed, unsigned int *seed) {
    for (;;) {
        if (*attempt == SIZE_MAX) {
            return GrB_INVALID_VALUE;
        }
        ++*attempt;
        shuffle_prefix(pool, pool_size, size, seed);
        uint64_t hash = sources_hash(pool, size);
        bool duplicate = false;
        for (size_t i = 0; i < query && !duplicate; i++) {
            if (history[i].hash == hash) {
                GrB_Info status = same_sources(pool, pool_size, size, initial_seed, history[i].attempt, &duplicate);
                if (status != GrB_SUCCESS) {
                    return status;
                }
            }
        }
        if (!duplicate) {
            history[query] = (QuerySignature){.hash = hash, .attempt = *attempt};
            return GrB_SUCCESS;
        }
    }
}

static GrB_Info measure_queries(FILE *output, const AlgorithmEntry *const *algorithms, const AdapterMethods *adapters,
                                size_t count, GrB_Index *pool, size_t pool_size, size_t size, size_t queries,
                                size_t repeats, unsigned int seed) {
    QuerySignature *history = size > 1 ? calloc(queries, sizeof(*history)) : NULL;
    if (size > 1 && history == NULL) {
        return GrB_OUT_OF_MEMORY;
    }
    unsigned int initial_seed = seed;
    size_t attempt = 0;
    fputs("query,algorithm,repeat,elapsed_ns,peak_rss_kib\n", output);
    for (size_t q = 0; q < queries; q++) {
        GrB_Info status = GrB_SUCCESS;
        const GrB_Index *sources = pool;
        if (size == 1) {
            // Take successive vertices from one partial shuffle for singleton queries.
            shuffle_prefix(pool + q, pool_size - q, 1, &seed);
            sources = pool + q;
        } else if (size > 1) {
            status = sample_sources(pool, pool_size, size, history, q, &attempt, initial_seed, &seed);
        }
        GrB_Vector reference = NULL;
        for (size_t a = 0; a < count && status == GrB_SUCCESS; a++) {
            const AdapterMethods *adapter = &adapters[a];
            if (size != 0) {
                status = adapter->set_sources(sources, size);
            }
            for (size_t r = 0; r < repeats && status == GrB_SUCCESS; r++) {
                uint64_t elapsed;
                ssize_t peak;
                status = measure_run(adapter, &elapsed, &peak, count == 2 && r + 1 == repeats ? &reference : NULL);
                if (status == GrB_SUCCESS && fprintf(output, "%zu,%s,%zu,%" PRIu64 ",%zd\n", q + 1, algorithms[a]->name,
                                                     r + 1, elapsed, peak) < 0) {
                    status = GrB_PANIC;
                }
            }
        }
        GrB_Vector_free(&reference);
        if (status != GrB_SUCCESS) {
            fprintf(stderr, "Experiment query %zu failed\n", q + 1);
            free(history);
            return status;
        }
    }
    free(history);
    return ferror(output) ? GrB_PANIC : GrB_SUCCESS;
}

int run_experiment(char *config_path, const ExperimentArgs *args) {
    bool baseline = strcmp(args->mode, "baseline") == 0;
    bool paired = strcmp(args->mode, "paired") == 0;
    uintmax_t size = 0, queries = 1, seed = 0;
    if (config_path == NULL || args->results_file == NULL || (!baseline && !paired && strcmp(args->mode, "rsm") != 0) ||
        (baseline && (args->source_size || args->chunks || args->seed || args->batched)) ||
        (!baseline && (!parse_uint(args->source_size, &size) || size == 0 || size > INT32_MAX ||
                       size > SIZE_MAX / sizeof(GrB_Index) || !parse_uint(args->chunks, &queries) || queries == 0 ||
                       queries > SIZE_MAX || !parse_uint(args->seed, &seed) || seed > UINT_MAX))) {
        fprintf(stderr, "Use --experiment baseline|paired|rsm with -c and --results-file. "
                        "Source queries also need --source-size, --chunks and --seed.\n");
        return EXIT_FAILURE;
    }

    size_t config_count;
    char *config_text;
    config_row *configs = get_configs_from_file(config_path, &config_count, &config_text);
    if (config_count != 1 || (!baseline && configs[0].start_nodes_path == NULL)) {
        fprintf(stderr, "Expected one config row with a pool in column four for source queries\n");
        free(configs);
        free(config_text);
        return EXIT_FAILURE;
    }
    if (baseline) {
        configs[0].start_nodes_path = NULL;
    }
    ParserResult parsed = parser(configs[0], false);
    free(configs);
    free(config_text);

    if (!baseline && !valid_pool(&parsed, size)) {
        fprintf(
            stderr,
            "Expected an ordered pool of valid vertices within the rand_r range and at least source-size entries\n");
        free_parser_result(&parsed);
        return EXIT_FAILURE;
    }
    if (!baseline && !enough_subsets(parsed.start_nodes_count, size, queries)) {
        fprintf(stderr, "Requested more distinct queries than there are source subsets\n");
        free_parser_result(&parsed);
        return EXIT_FAILURE;
    }
    FILE *output = fopen(args->results_file, "wx");
    if (output == NULL) {
        fprintf(stderr, "Could not open %s\n", args->results_file);
        free_parser_result(&parsed);
        return EXIT_FAILURE;
    }
    setvbuf(output, NULL, _IOLBF, 0);

    const AlgorithmEntry *algorithms[2];
    const AlgorithmEntry *rsm = NULL;
    size_t count = 0;
    if (baseline) {
        algorithms[count++] = registry_find("CFL_adv");
    } else {
        if (paired) {
            algorithms[count++] = registry_find("CFL_multsrc_adv");
        }
        rsm = registry_find("CFL_CFPQ_RSM");
        algorithms[count++] = rsm;
    }

    AdapterMethods adapters[2];
    for (size_t i = 0; i < count; i++) {
        adapters[i] = algorithms[i]->get_methods();
    }

    GrB_Index *pool = parsed.start_nodes;
    size_t pool_size = parsed.start_nodes_count;
    parsed.start_nodes = NULL;
    parsed.start_nodes_count = 0;

    GrB_Info status = adapters[0].setup();
    bool initialized = status == GrB_SUCCESS;
    size_t prepared = 0;
    while (status == GrB_SUCCESS && prepared < count) {
        bool is_rsm = algorithms[prepared] == rsm;
        AlgorithmOptions options = {
            .optimizations = is_rsm ? 0 : OPT_EMPTY | OPT_FORMAT | OPT_LAZY | OPT_BLOCK,
            .use_start_nodes = !baseline,
            .batch_terminal_transitions = is_rsm && args->batched,
        };
        status = algorithms[prepared]->prepare(&adapters[prepared], &parsed, &options);
        if (status == GrB_SUCCESS) {
            prepared++;
        }
    }
    free_parser_result(&parsed);

    if (status == GrB_SUCCESS) {
        status = measure_queries(output, algorithms, adapters, count, pool, pool_size, size, queries, args->repeats,
                                 (unsigned int)seed);
    }
    free(pool);
    while (prepared > 0) {
        GrB_Info cleanup = adapters[--prepared].cleanup();
        if (status == GrB_SUCCESS) {
            status = cleanup;
        }
    }
    if (initialized) {
        GrB_Info teardown = adapters[0].teardown();
        if (status == GrB_SUCCESS) {
            status = teardown;
        }
    }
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
