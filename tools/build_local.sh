#!/usr/bin/env bash
set -eu

REPO_ROOT=/home/hollow/repo
BUILD_DIR="$REPO_ROOT/CFG_bench/build"
LAGRAPH_BUILD="$BUILD_DIR/dependencies/lagraph-optimized"
LAGRAPH_INCLUDE="$REPO_ROOT/LAGraph/include"
GRAPHBLAS_BUILD="$BUILD_DIR/dependencies/graphblas"
GRAPHBLAS_INCLUDE="$REPO_ROOT/GraphBLAS/Include"

cd -- "$REPO_ROOT/CFG_bench"
unset LD_LIBRARY_PATH LD_PRELOAD

make -B all BUILD_DIR="$BUILD_DIR" \
    INCLUDES="-Isrc -Isrc/adapters -I\"$LAGRAPH_INCLUDE\" -I\"$GRAPHBLAS_INCLUDE\"" \
    LDLIBS="\"$LAGRAPH_BUILD/experimental/liblagraphx.so\" \"$LAGRAPH_BUILD/src/liblagraph.so\" \
            \"$GRAPHBLAS_BUILD/libgraphblas.so\" \
            -Wl,-rpath,\"$LAGRAPH_BUILD/experimental:$LAGRAPH_BUILD/src:$GRAPHBLAS_BUILD\""
