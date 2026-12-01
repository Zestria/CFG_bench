#!/usr/bin/env bash
set -eu

REPO_ROOT=/home/hollow/repo
DEPS_DIR="$REPO_ROOT/CFG_bench/build/dependencies"
GRAPHBLAS_SOURCE="$REPO_ROOT/GraphBLAS"
LAGRAPH_SOURCE="$REPO_ROOT/LAGraph"
BUILD_TYPE=Release
JOBS=12

GRAPHBLAS_BUILD="$DEPS_DIR/graphblas"
CMAKE_FLAGS=(-DCMAKE_BUILD_TYPE="$BUILD_TYPE" -DBUILD_SHARED_LIBS=ON -DBUILD_STATIC_LIBS=OFF)

cmake -S "$GRAPHBLAS_SOURCE" -B "$GRAPHBLAS_BUILD" "${CMAKE_FLAGS[@]}" -DSUITESPARSE_USE_CUDA=OFF
cmake --build "$GRAPHBLAS_BUILD" --target GraphBLAS --parallel "$JOBS"

LAGRAPH_BUILD="$DEPS_DIR/lagraph-optimized"
# Drop the source-selection hook from existing CMake caches.
cmake -S "$LAGRAPH_SOURCE" -B "$LAGRAPH_BUILD" "${CMAKE_FLAGS[@]}" \
    -DBUILD_TESTING=OFF -DGraphBLAS_DIR="$GRAPHBLAS_BUILD" \
    -U CMAKE_PROJECT_LAGraph_INCLUDE -U RSM_SOURCE_TO_EXCLUDE
cmake --build "$LAGRAPH_BUILD" --target LAGraphX --parallel "$JOBS"
