#!/usr/bin/env bash
set -euo pipefail

cd -- "$(dirname -- "$0")/.."
unset LD_LIBRARY_PATH LD_PRELOAD
export GRAPHBLAS_CACHE_PATH="${GRAPHBLAS_CACHE_PATH:-$PWD/build/dependencies/graphblas/jit-cache}"

./tools/build_local.sh

inputs=finalresults/2026-12-22/inputs
out=$(mktemp -d results/fixed-boundaries.XXXXXXXX)
printf 'Results: %s\n' "$out"

# Query counts use the historical 95% Wilson lower bounds rounded down to
# hundredths, minus 0.10, in Cochran's formula with finite population correction.
# Java Points-To: the upper points are the largest tested sizes.
build/cfg_bench -c "$inputs/java_points_to/lusearch/graph.csv" --experiment baseline -r 20 --results-file "$out/java-lusearch-baseline.csv"
build/cfg_bench -c "$inputs/java_points_to/lusearch/graph.csv" --experiment paired -b -r 3 --source-size 10 --chunks 264 --seed 2321821701 --results-file "$out/java-lusearch-lower-s10.csv"
build/cfg_bench -c "$inputs/java_points_to/lusearch/graph.csv" --experiment rsm -b -r 3 --source-size 1000 --chunks 151 --seed 1251866398 --results-file "$out/java-lusearch-upper-s1000.csv"

build/cfg_bench -c "$inputs/java_points_to/avrora/graph.csv" --experiment baseline -r 20 --results-file "$out/java-avrora-baseline.csv"
build/cfg_bench -c "$inputs/java_points_to/avrora/graph.csv" --experiment paired -b -r 3 --source-size 100 --chunks 151 --seed 2132685305 --results-file "$out/java-avrora-lower-s100.csv"
build/cfg_bench -c "$inputs/java_points_to/avrora/graph.csv" --experiment rsm -b -r 3 --source-size 1000 --chunks 151 --seed 2163790086 --results-file "$out/java-avrora-upper-s1000.csv"

build/cfg_bench -c "$inputs/java_points_to/batik/graph.csv" --experiment baseline -r 20 --results-file "$out/java-batik-baseline.csv"
build/cfg_bench -c "$inputs/java_points_to/batik/graph.csv" --experiment paired -b -r 3 --source-size 100 --chunks 151 --seed 990014225 --results-file "$out/java-batik-lower-s100.csv"
build/cfg_bench -c "$inputs/java_points_to/batik/graph.csv" --experiment rsm -b -r 3 --source-size 10000 --chunks 151 --seed 2531436690 --results-file "$out/java-batik-upper-s10000.csv"

# Context-sensitive data flow (aa)
build/cfg_bench -c "$inputs/aa/nab/graph.csv" --experiment baseline -r 20 --results-file "$out/aa-nab-baseline.csv"
build/cfg_bench -c "$inputs/aa/nab/graph.csv" --experiment paired -b -r 3 --source-size 10 --chunks 382 --seed 459042333 --results-file "$out/aa-nab-lower-s10.csv"
build/cfg_bench -c "$inputs/aa/nab/graph.csv" --experiment rsm -b -r 3 --source-size 1000 --chunks 151 --seed 2612705886 --results-file "$out/aa-nab-upper-s1000.csv"

build/cfg_bench -c "$inputs/aa/leela/graph.csv" --experiment baseline -r 20 --results-file "$out/aa-leela-baseline.csv"
build/cfg_bench -c "$inputs/aa/leela/graph.csv" --experiment paired -b -r 3 --source-size 100 --chunks 151 --seed 1366974945 --results-file "$out/aa-leela-lower-s100.csv"
build/cfg_bench -c "$inputs/aa/leela/graph.csv" --experiment rsm -b -r 3 --source-size 1000 --chunks 151 --seed 4235333214 --results-file "$out/aa-leela-upper-s1000.csv"

build/cfg_bench -c "$inputs/aa/cactus/graph.csv" --experiment baseline -r 20 --results-file "$out/aa-cactus-baseline.csv"
build/cfg_bench -c "$inputs/aa/cactus/graph.csv" --experiment paired -b -r 3 --source-size 10 --chunks 151 --seed 3346915013 --results-file "$out/aa-cactus-lower-s10.csv"
build/cfg_bench -c "$inputs/aa/cactus/graph.csv" --experiment rsm -b -r 3 --source-size 1000 --chunks 296 --seed 4130249878 --results-file "$out/aa-cactus-upper-s1000.csv"

# Field-sensitive alias analysis (vf)
build/cfg_bench -c "$inputs/vf/xz_field_sensitive_alias/graph.csv" --experiment baseline -r 20 --results-file "$out/vf-xz-baseline.csv"
build/cfg_bench -c "$inputs/vf/xz_field_sensitive_alias/graph.csv" --experiment paired -b -r 3 --source-size 1 --chunks 164 --seed 1000503757 --results-file "$out/vf-xz-lower-s1.csv"
build/cfg_bench -c "$inputs/vf/xz_field_sensitive_alias/graph.csv" --experiment rsm -b -r 3 --source-size 10 --chunks 151 --seed 1382501186 --results-file "$out/vf-xz-upper-s10.csv"

build/cfg_bench -c "$inputs/vf/nab_field_sensitive_alias/graph.csv" --experiment baseline -r 20 --results-file "$out/vf-nab-baseline.csv"
build/cfg_bench -c "$inputs/vf/nab_field_sensitive_alias/graph.csv" --experiment paired -b -r 3 --source-size 1 --chunks 176 --seed 1844175365 --results-file "$out/vf-nab-lower-s1.csv"
build/cfg_bench -c "$inputs/vf/nab_field_sensitive_alias/graph.csv" --experiment rsm -b -r 3 --source-size 100 --chunks 151 --seed 2294022858 --results-file "$out/vf-nab-upper-s100.csv"

build/cfg_bench -c "$inputs/vf/x264_field_sensitive_alias/graph.csv" --experiment baseline -r 20 --results-file "$out/vf-x264-baseline.csv"
build/cfg_bench -c "$inputs/vf/x264_field_sensitive_alias/graph.csv" --experiment paired -b -r 3 --source-size 1 --chunks 348 --seed 2767864389 --results-file "$out/vf-x264-lower-s1.csv"
build/cfg_bench -c "$inputs/vf/x264_field_sensitive_alias/graph.csv" --experiment rsm -b -r 3 --source-size 100 --chunks 151 --seed 4259046666 --results-file "$out/vf-x264-upper-s100.csv"

# C alias analysis: mm uses the confirmed upper point s=10000.
build/cfg_bench -c "$inputs/c_alias/init/graph.csv" --experiment baseline -r 20 --results-file "$out/c-alias-init-baseline.csv"
build/cfg_bench -c "$inputs/c_alias/init/graph.csv" --experiment paired -r 3 --source-size 1 --chunks 151 --seed 3784954173 --results-file "$out/c-alias-init-lower-s1.csv"
build/cfg_bench -c "$inputs/c_alias/init/graph.csv" --experiment rsm -r 3 --source-size 10000 --chunks 151 --seed 1992454050 --results-file "$out/c-alias-init-upper-s10000.csv"

build/cfg_bench -c "$inputs/c_alias/mm/graph.csv" --experiment baseline -r 20 --results-file "$out/c-alias-mm-baseline.csv"
build/cfg_bench -c "$inputs/c_alias/mm/graph.csv" --experiment paired -r 3 --source-size 1 --chunks 151 --seed 1639441833 --results-file "$out/c-alias-mm-lower-s1.csv"
build/cfg_bench -c "$inputs/c_alias/mm/graph.csv" --experiment rsm -r 3 --source-size 10000 --chunks 151 --seed 1854091162 --results-file "$out/c-alias-mm-upper-s10000.csv"

build/cfg_bench -c "$inputs/c_alias/block/graph.csv" --experiment baseline -r 20 --results-file "$out/c-alias-block-baseline.csv"
build/cfg_bench -c "$inputs/c_alias/block/graph.csv" --experiment paired -r 3 --source-size 1 --chunks 151 --seed 1078961533 --results-file "$out/c-alias-block-lower-s1.csv"
build/cfg_bench -c "$inputs/c_alias/block/graph.csv" --experiment rsm -r 3 --source-size 100000 --chunks 151 --seed 4108714126 --results-file "$out/c-alias-block-upper-s100000.csv"

# RDF hierarchy
build/cfg_bench -c "$inputs/rdf/eclass/graph.csv" --experiment baseline -r 20 --results-file "$out/rdf-eclass-baseline.csv"
build/cfg_bench -c "$inputs/rdf/eclass/graph.csv" --experiment paired -r 3 --source-size 1 --chunks 150 --seed 4162680521 --results-file "$out/rdf-eclass-lower-s1.csv"
build/cfg_bench -c "$inputs/rdf/eclass/graph.csv" --experiment rsm -r 3 --source-size 1000 --chunks 207 --seed 44783166 --results-file "$out/rdf-eclass-upper-s1000.csv"

build/cfg_bench -c "$inputs/rdf/go/graph.csv" --experiment baseline -r 20 --results-file "$out/rdf-go-baseline.csv"
build/cfg_bench -c "$inputs/rdf/go/graph.csv" --experiment paired -r 3 --source-size 1 --chunks 150 --seed 878492573 --results-file "$out/rdf-go-lower-s1.csv"
build/cfg_bench -c "$inputs/rdf/go/graph.csv" --experiment rsm -r 3 --source-size 1000 --chunks 317 --seed 460865930 --results-file "$out/rdf-go-upper-s1000.csv"

build/cfg_bench -c "$inputs/rdf/go_hierarchy/graph.csv" --experiment baseline -r 20 --results-file "$out/rdf-go-hierarchy-baseline.csv"
build/cfg_bench -c "$inputs/rdf/go_hierarchy/graph.csv" --experiment paired -r 3 --source-size 1 --chunks 148 --seed 3588741745 --results-file "$out/rdf-go-hierarchy-lower-s1.csv"
build/cfg_bench -c "$inputs/rdf/go_hierarchy/graph.csv" --experiment rsm -r 3 --source-size 100 --chunks 296 --seed 2387165778 --results-file "$out/rdf-go-hierarchy-upper-s100.csv"
