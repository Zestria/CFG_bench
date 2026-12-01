#pragma once

#include <stdbool.h>
#include <stddef.h>

typedef struct {
    const char *mode;
    const char *source_size;
    const char *chunks;
    const char *seed;
    const char *results_file;
    size_t repeats;
    bool batched;
} ExperimentArgs;

int run_experiment(char *config_path, const ExperimentArgs *args);
