"""Run the CFG_bench campaign and save raw measurements."""

import argparse
import csv
import hashlib
import json
import os
import platform
import shlex
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BUILD = ROOT / "build"
BATCHED_GRAMMARS = {"java_points_to", "aa", "vf"}
STAGES = {"search": 0, "repeat_lower": 1, "repeat_upper": 2}
CFL_ADV = "CFL_adv"
CFL_MULTSRC = "CFL_multsrc_adv"
RSM = "CFL_CFPQ_RSM"
GENERATOR = "rand_r-partial-fisher-yates-unique-v2"


def command(log, argv):
    args = list(map(str, argv))
    print(shlex.join(args), file=log, flush=True)
    env = os.environ.copy()
    env.pop("LD_LIBRARY_PATH", None)
    env.pop("LD_PRELOAD", None)
    env.setdefault("GRAPHBLAS_CACHE_PATH", str(ROOT / "build/dependencies/graphblas/jit-cache"))
    subprocess.run(args, cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT, check=True)


def read_config(path):
    with path.open(newline="") as stream:
        rows = [row for row in csv.reader(stream) if row]
    if not rows or any(
        len(row) not in (3, 4) or any(not field or any(c in field for c in ',\r\n"') for field in row) for row in rows
    ):
        raise ValueError(f"{path}: expected graph,grammar,expected_result[,pool] without a header")
    return rows


def point_seed(seed, graph, grammar, stage, size):
    data = json.dumps([seed, graph, grammar, stage, size]).encode()
    value = int.from_bytes(hashlib.blake2b(data, digest_size=4).digest(), "big")
    # Distinct stage bits also separate lower and upper repeats at the same size.
    return (value & ~3) | STAGES[stage]


def bounded_population(pool_size, source_size, limit):
    """Return min(comb(pool_size, source_size), limit) without huge integers."""
    if not 1 <= source_size <= pool_size:
        raise ValueError("source size must be between one and the pool size")
    population = 1
    for i in range(1, min(source_size, pool_size - source_size) + 1):
        population = population * (pool_size - i + 1) // i
        if population >= limit:
            return limit
    return population


def cochran_queries(pool_size, source_size):
    # n0 = 384.16 = 9604/25 (95% confidence, 5% margin, p=0.5).
    # At a population of one million or more, the rounded result is always 385.
    population = bounded_population(pool_size, source_size, 1_000_000)
    numerator = 9604 * population
    denominator = 25 * population + 9579
    return (numerator + denominator - 1) // denominator


def elapsed_times(path):
    times = {}
    with path.open(newline="") as stream:
        for row in csv.DictReader(stream):
            times.setdefault(row["algorithm"], []).append(int(row["elapsed_ns"]))
    return times


def run_graph(row, directory, master_seed, libc, metadata, log):
    graph, grammar, expected = row[:3]
    config = directory / "graph.csv"
    if len(row) == 4:
        pool = (ROOT / row[3]).resolve()
    else:
        extract_config = directory / "extract.csv"
        extract_config.write_text(f"{graph},{grammar},{expected}\n")
        command(log, [BUILD / "pairs_extractor", "-c", extract_config, "-o", directory, "--start-only"])
        pool = directory / f"{Path(grammar).stem}_{Path(graph).stem}_start.result"

    digest = hashlib.sha256()
    eligible = 0
    with pool.open("rb") as stream:
        for line in stream:
            digest.update(line)
            eligible += bool(line.strip())
    pool_sha256 = digest.hexdigest()
    config.write_text(f"{graph},{grammar},{expected},{pool}\n")
    batched = Path(grammar).stem in BATCHED_GRAMMARS

    def measure(stage, mode, size=None, queries=1, repeats=1):
        path = directory / (f"search-{size}.csv" if stage == "search" else f"{stage}.csv")
        argv = [BUILD / "cfg_bench", "-c", config, "--experiment", mode, "-r", repeats, "--results-file", path]
        seed = None
        if size is not None:
            seed = point_seed(master_seed, graph, grammar, stage, size)
            argv.extend(("--source-size", size, "--chunks", queries, "--seed", seed))
            if batched:
                argv.append("-b")
        metadata.writerow(
            (
                graph,
                grammar,
                stage,
                mode,
                size,
                queries,
                repeats,
                size is not None and batched,
                seed,
                GENERATOR if size is not None else None,
                libc,
                pool,
                pool_sha256,
                eligible,
                path.relative_to(directory.parent),
            )
        )
        print(f"{graph} {path.stem}", flush=True)
        command(log, argv)
        return path

    baseline = sorted(elapsed_times(measure("baseline", "baseline", repeats=20))[CFL_ADV])
    if len(baseline) != 20:
        raise ValueError(f"{graph}: expected 20 baseline timings")
    baseline_twice = baseline[9] + baseline[10]
    if not eligible:
        return

    lower = upper = previous_pass = largest_pass = None
    best_size, best_wins, best_queries = 1, -1, 1
    size = 1
    while size <= eligible:
        paired = lower is None
        queries = bounded_population(eligible, size, 20)
        threshold = (3 * queries + 3) // 4
        times = elapsed_times(measure("search", "paired" if paired else "rsm", size, queries))
        rsm = times[RSM]
        if len(rsm) != queries or (paired and len(times[CFL_MULTSRC]) != queries):
            raise ValueError(f"{graph}: expected {queries} timings per algorithm at s={size}")
        if paired:
            wins = sum(a < b for a, b in zip(rsm, times[CFL_MULTSRC]))
            if wins * best_queries > best_wins * queries:
                best_size, best_wins, best_queries = size, wins, queries
            if wins >= threshold:
                lower = size

        passed = sum(2 * t < baseline_twice for t in rsm) >= threshold
        if passed:
            largest_pass = size
        elif upper is None and previous_pass is not None:
            upper = previous_pass
        previous_pass = size if passed else None
        if lower is not None and upper is not None:
            break
        size *= 10

    lower_size = lower or best_size
    upper_size = upper or largest_pass or 1
    measure("repeat_lower", "paired", lower_size, cochran_queries(eligible, lower_size), 3)
    measure("repeat_upper", "rsm", upper_size, cochran_queries(eligible, upper_size), 3)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("-c", "--config", type=Path, default=ROOT / "configs/experiment.csv")
    parser.add_argument("--output", type=Path, default=ROOT / "results/three-graphs")
    parser.add_argument("--seed", type=int, default=2026)
    args = parser.parse_args()
    try:
        rows = read_config(args.config)
        args.output.mkdir(parents=True, exist_ok=True)
        output = Path(tempfile.mkdtemp(prefix="experiment.", dir=args.output.resolve()))
        libc = os.confstr("CS_GNU_LIBC_VERSION") or " ".join(platform.libc_ver()).strip()
        print(f"Run directory: {output}", flush=True)
        with (
            (output / "run.log").open("x") as log,
            (output / "measurements.csv").open("x", newline="", buffering=1) as manifest,
        ):
            metadata = csv.writer(manifest)
            metadata.writerow(
                (
                    "graph",
                    "grammar",
                    "stage",
                    "mode",
                    "source_size",
                    "queries",
                    "repeats",
                    "rsm_batched",
                    "seed",
                    "generator",
                    "libc",
                    "pool",
                    "pool_sha256",
                    "pool_size",
                    "raw_csv",
                )
            )
            for index, row in enumerate(rows, 1):
                directory = output / f"{index:02d}-{Path(row[0]).stem}"
                directory.mkdir()
                run_graph(row, directory, args.seed, libc, metadata, log)
    except (OSError, ValueError, KeyError, csv.Error, subprocess.CalledProcessError) as error:
        parser.exit(1, f"{error}\nSee the run directory for logs.\n")


if __name__ == "__main__":
    main()
