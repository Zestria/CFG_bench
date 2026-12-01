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

static GrB_Info measure_run(const AdapterMethods *adapter, uint64_t *elapsed, ssize_t *peak,
                            GrB_Vector *reference) {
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
        *elapsed = (uint64_t)(end.tv_sec - start.tv_sec) * UINT64_C(1000000000)
                   + (uint64_t)end.tv_nsec - (uint64_t)start.tv_nsec;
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

static void sample_sources(GrB_Index *sources, size_t size, const GrB_Index *pool, size_t pool_size,
                           unsigned int *seed) {
    uint64_t range = (uint64_t)RAND_MAX + 1;
    uint64_t limit = range - range % pool_size;
    for (size_t i = 0; i < size; i++) {
        unsigned int draw;
        do {
            draw = (unsigned int)rand_r(seed);
        } while (draw >= limit);
        sources[i] = pool[draw % pool_size];
    }
}

static GrB_Info measure_queries(FILE *output, const AlgorithmEntry *const *algorithms,
                               const AdapterMethods *adapters, size_t count, const GrB_Index *pool,
                               size_t pool_size, GrB_Index *sources, size_t size, size_t queries, size_t repeats,
                               unsigned int seed) {
    fputs("query,algorithm,repeat,elapsed_ns,peak_rss_kib\n", output);
    for (size_t q = 0; q < queries; q++) {
        if (size != 0) {
            sample_sources(sources, size, pool, pool_size, &seed);
        }
        GrB_Vector reference = NULL;
        GrB_Info status = GrB_SUCCESS;
        for (size_t a = 0; a < count && status == GrB_SUCCESS; a++) {
            const AdapterMethods *adapter = &adapters[a];
            if (size != 0) {
                status = adapter->set_sources(sources, size);
            }
            for (size_t r = 0; r < repeats && status == GrB_SUCCESS; r++) {
                uint64_t elapsed;
                ssize_t peak;
                status = measure_run(adapter, &elapsed, &peak, count == 2 && r + 1 == repeats ? &reference : NULL);
                if (status == GrB_SUCCESS &&
                    fprintf(output, "%zu,%s,%zu,%" PRIu64 ",%zd\n", q + 1, algorithms[a]->name, r + 1, elapsed, peak) < 0) {
                    status = GrB_PANIC;
                }
            }
        }
        GrB_Vector_free(&reference);
        if (status != GrB_SUCCESS) {
            fprintf(stderr, "Experiment query %zu failed\n", q + 1);
            return status;
        }
    }
    return ferror(output) ? GrB_PANIC : GrB_SUCCESS;
}

int run_experiment(char *config_path, const ExperimentArgs *args) {
    bool baseline = strcmp(args->mode, "baseline") == 0;
    bool paired = strcmp(args->mode, "paired") == 0;
    uintmax_t size = 0, queries = 1, seed = 0;
    if (config_path == NULL || args->results_file == NULL ||
        (!baseline && !paired && strcmp(args->mode, "rsm") != 0) ||
        (baseline && (args->source_size || args->chunks || args->seed || args->batched)) ||
        (!baseline && (!parse_uint(args->source_size, &size) || size == 0 || size > INT32_MAX ||
                       size > SIZE_MAX / sizeof(GrB_Index) ||
                       !parse_uint(args->chunks, &queries) || queries == 0 || queries > SIZE_MAX ||
                       !parse_uint(args->seed, &seed) || seed > UINT_MAX))) {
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
        fprintf(stderr, "Expected an ordered pool of valid vertices within the rand_r range and at least source-size entries\n");
        free_parser_result(&parsed);
        return EXIT_FAILURE;
    }
    GrB_Index *sources = baseline ? NULL : malloc(size * sizeof(*sources));
    FILE *output = fopen(args->results_file, "wx");
    if ((!baseline && sources == NULL) || output == NULL) {
        fprintf(stderr, "Could not allocate experiment sources or open %s\n", args->results_file);
        if (output != NULL) {
            fclose(output);
        }
        free(sources);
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
        status = measure_queries(output, algorithms, adapters, count, pool, pool_size, sources, size,
                                 queries, args->repeats, (unsigned int)seed);
    }
    free(pool);
    free(sources);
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
