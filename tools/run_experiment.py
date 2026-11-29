"""Run the source-size experiments without warm-up."""

import argparse
import csv
import subprocess
import sys
import tempfile
from pathlib import Path
from statistics import median

from run_java_points_to import (
    BUILD,
    GRAMMARS,
    ROOT,
    command,
    master_seed,
    point_seed,
    pool_size,
    prepare,
    read_config,
    select_grammar,
    write_csv,
)

VARIABLE_GRAMMARS = {"aa", "vf", "java_points_to"}
BASELINE_RUNS = 5
QUERIES = 20
MIN_WINS = 15


def baseline_median(path):
    with path.open(newline="") as stream:
        rows = list(csv.DictReader(stream))
    if len(rows) != BASELINE_RUNS:
        raise ValueError(f"{path}: expected {BASELINE_RUNS} baseline measurements")
    try:
        times = [int(row["cfl_ns"]) for row in rows]
        if min(times) < 0 or [int(row["round"]) for row in rows] != list(range(1, BASELINE_RUNS + 1)):
            raise ValueError("invalid round or time")
    except (KeyError, TypeError, ValueError) as error:
        raise ValueError(f"{path}: invalid CFL baseline: {error}") from error
    return median(times)


def count_wins(path, size, cfl_median, paired):
    multsrc_wins = 0 if paired else None
    all_pairs_wins = 0
    count = 0
    with path.open(newline="") as stream:
        for count, row in enumerate(csv.DictReader(stream), start=1):
            try:
                if int(row["query"]) != count or len(row["sources"].split()) != size:
                    raise ValueError("invalid query or source count")
                rsm = int(row["rsm_ns_1"])
                if rsm < 0:
                    raise ValueError("negative RSM time")
                if paired:
                    multsrc = int(row["cfl_ns_1"])
                    if multsrc < 0:
                        raise ValueError("negative CFL time")
                    multsrc_wins += rsm < multsrc
                elif int(row["cfl_median_twice_ns"]) != 2 * cfl_median:
                    raise ValueError("CFL median differs from the graph baseline")
                all_pairs_wins += rsm < cfl_median
            except (AttributeError, KeyError, TypeError, ValueError) as error:
                raise ValueError(f"{path}: invalid query {count}: {error}") from error
    if count != QUERIES:
        raise ValueError(f"{path}: expected {QUERIES} queries, got {count}")
    return multsrc_wins, all_pairs_wins


def run_graph(row, graph_dir, stage, seed, batched, compare_multsrc, points):
    graph, cnf, _, pool = row
    eligible = pool_size(ROOT / pool)
    if not eligible:
        return (graph, cnf, batched, eligible, None, None, None, None, "no_sources")

    config = graph_dir / "graph.csv"
    write_csv(config, [row])
    bench = [BUILD / "cfg_bench", "--cold-experiment", "-c", config]
    log = stage / "run.log"
    baseline = graph_dir / "cfl-baseline.csv"
    command(log, [*bench, "--all-pairs-baseline", "--results-file", baseline])
    cfl_median = baseline_median(baseline)
    print(f"{graph} CFL_adv median {cfl_median} ns", flush=True)

    lower = upper = last = None
    size = 1
    while size <= eligible:
        paired = compare_multsrc and lower is None
        query_seed = point_seed(seed, row, "cold", size)
        raw = graph_dir / f"point-{size}.csv"
        argv = [
            *bench,
            "--source-size",
            size,
            "--chunks",
            QUERIES,
            "--seed",
            query_seed,
            "--results-file",
            raw,
        ]
        if not paired:
            argv.extend(("--all-pairs", "--cfl-median-twice-ns", 2 * cfl_median))
        if batched:
            argv.append("-b")
        command(log, argv)
        multsrc_wins, all_pairs_wins = count_wins(raw, size, cfl_median, paired)
        points.writerow((graph, cnf, size, query_seed, multsrc_wins, all_pairs_wins, raw.relative_to(stage)))
        last = size
        if paired:
            print(f"{graph} s={size}, RSM won {multsrc_wins}/{QUERIES} against CFL_multsrc_adv", flush=True)
            if multsrc_wins >= MIN_WINS:
                lower = size
        print(f"{graph} s={size}, RSM won {all_pairs_wins}/{QUERIES} against the CFL_adv median", flush=True)
        if (not compare_multsrc or lower is not None) and all_pairs_wins < MIN_WINS:
            upper = size
            break
        size *= 10

    if upper is not None:
        status = "no_window" if lower == upper else "confirmed"
    else:
        status = "lower_not_found" if compare_multsrc and lower is None else "upper_not_found"
    return (graph, cnf, batched, eligible, cfl_median, lower, upper, last, status)


def run(args):
    pools = args.directory / "pools.csv"
    if not pools.exists():
        prepare(args)
    elif args.config is not None:
        raise ValueError(f"{pools} already exists. Omit --config to reuse the pools or choose another directory")

    rows = select_grammar(read_config(pools, 4), args.grammar, pools)
    compare_multsrc = args.grammar in VARIABLE_GRAMMARS
    batched = compare_multsrc if args.batched is None else args.batched
    stage = Path(tempfile.mkdtemp(prefix="experiment.", dir=args.directory))
    print(f"Run directory: {stage}", flush=True)
    csv.field_size_limit(sys.maxsize)
    with (
        (stage / "points.csv").open("x", newline="", buffering=1) as point_file,
        (stage / "intervals.csv").open("x", newline="", buffering=1) as interval_file,
    ):
        points = csv.writer(point_file)
        intervals = csv.writer(interval_file)
        points.writerow(("graph", "cnf", "source_size", "seed", "wins_vs_multsrc", "wins_vs_all_pairs", "raw_csv"))
        intervals.writerow(
            ("graph", "cnf", "rsm_batched", "eligible_count", "cfl_median_ns", "lower", "upper", "last_size", "status")
        )
        for i, row in enumerate(rows, start=1):
            graph_dir = stage / f"{i:02d}-{Path(row[0]).stem}"
            graph_dir.mkdir()
            intervals.writerow(run_graph(row, graph_dir, stage, args.seed, batched, compare_multsrc, points))
    print(f"Results: {stage / 'intervals.csv'}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "directory", type=lambda value: Path(value).resolve(), help="Campaign directory for pools and runs"
    )
    parser.add_argument("--grammar", required=True, choices=GRAMMARS)
    parser.add_argument(
        "--config", type=lambda value: Path(value).resolve(), help="Graph config for preparing new pools"
    )
    parser.add_argument("--batched", action=argparse.BooleanOptionalAction, help="Batch RSM terminal transitions")
    parser.add_argument("--seed", type=master_seed, default=2026)
    parser.set_defaults(reuse_candidates=None)
    args = parser.parse_args()
    try:
        run(args)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"{error}\nSee the campaign directory for logs.\n")


if __name__ == "__main__":
    main()
