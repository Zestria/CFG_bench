#pragma once

#include <stdbool.h>

typedef struct {
    const char *source_size;
    const char *chunks;
    const char *seed;
    const char *results_file;
    bool all_pairs;
} ExperimentArgs;

int run_experiment(char *config_path, const ExperimentArgs *args);
