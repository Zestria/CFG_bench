#pragma once

#include <stdbool.h>

typedef struct {
    const char *source_size;
    const char *chunks;
    const char *seed;
    const char *results_file;
    const char *cfl_median_twice_ns;
    const char *stop_at_wins;
    bool cold;
    bool all_pairs;
    bool all_pairs_baseline;
    bool batch_terminal_transitions;
} ExperimentArgs;

int run_experiment(char *config_path, const ExperimentArgs *args);
