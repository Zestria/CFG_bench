"""Prepare eligible sources and run paired RSM experiments."""

import argparse
import csv
import hashlib
import json
import os
import shlex
import subprocess
import sys
import tempfile
from functools import partial
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BUILD = ROOT / "build/optimized"
CONFIG = ROOT / "configs/java_experiment.csv"
QUERIES = 20
CFL_BASELINE_ROUNDS = 10
MULTISOURCE_WINS = 15
ALL_PAIRS_LOSSES = 5
ALL_PAIRS_FUTILITY_WINS = QUERIES - ALL_PAIRS_LOSSES + 1
SOURCE_SIZE_STEP = 10
SOURCE_PERCENT_STEP = 5
LINEAR_START_SIZE = 100
LINEAR_SIZE_MULTIPLIER = 10
LINEAR_WINS = 15
LINEAR_MODE = "vs-all-pairs-linear"
LINEAR_GRAMMARS = ("c_alias", "aa", "vf", "rdf")
GRAMMARS = {
    "java_points_to": "java_points_to",
    "c_alias": "c_alias",
    "rdf": "nested_parentheses_subClassOf_type",
    "aa": "aa",
    "vf": "vf",
}


def read_config(path, columns):
    with path.open(newline="") as stream:
        rows = [row for row in csv.reader(stream) if row]
    if columns == 3 and rows[:1] == [["graph_path", "grammar_path"]]:
        rows = [[*row, "-1"] for row in rows[1:]]
    if not rows or any(
        len(row) != columns or any(not field or any(c in field for c in ',\r\n"') for field in row) for row in rows
    ):
        raise ValueError(f"{path}: expected a headerless CFG_bench config with {columns} columns")
    return rows


def select_grammar(rows, grammar, config, *, allowed_grammars=None):
    requested = (grammar,) if grammar is not None else allowed_grammars
    if requested is None:
        return rows
    stems = {GRAMMARS[name] for name in requested}
    selected = [row for row in rows if Path(row[1]).stem in stems]
    if not selected:
        raise ValueError(f"{config}: no graphs for the requested grammars ({', '.join(requested)})")
    return selected


def write_csv(path, rows):
    with path.open("x", newline="") as stream:
        csv.writer(stream, lineterminator="\n").writerows(rows)


def command(log_path, argv):
    args = list(map(str, argv))
    env = os.environ.copy()
    env.pop("LD_LIBRARY_PATH", None)
    env.pop("LD_PRELOAD", None)
    env.setdefault("GRAPHBLAS_CACHE_PATH", str(ROOT / "build/dependencies/graphblas/jit-cache"))
    with log_path.open("a") as log:
        print(shlex.join(args), file=log, flush=True)
        subprocess.run(args, cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT, check=True)


def pool_size(path):
    size = 0
    previous = -1
    with path.open() as stream:
        for line in stream:
            text = line.strip()
            if not text:
                continue
            if not (text.isascii() and text.isdecimal()):
                raise ValueError(f"{path}: expected one nonnegative vertex ID per line")
            node = int(text)
            if node <= previous:
                raise ValueError(f"{path}: vertex IDs must be strictly increasing")
            previous = node
            size += 1
    return size


def prepare(args, *, allowed_grammars=None):
    config = args.config
    if config is None:
        config = ROOT / f"configs/data/{args.grammar}.csv" if args.grammar else CONFIG
    rows = select_grammar(read_config(config, 3), args.grammar, config, allowed_grammars=allowed_grammars)
    names = [f"{Path(cnf).stem}_{Path(graph).stem}_start.result" for graph, cnf, _ in rows]
    if len(set(names)) != len(names):
        raise ValueError("Graph and grammar filenames produce duplicate candidate pool names")

    output = args.directory / "pools.csv"
    if output.exists():
        raise ValueError(f"{output} already exists. Use it for experiments or choose another campaign directory")
    args.directory.mkdir(parents=True, exist_ok=True)
    if args.reuse_candidates is None:
        pool_dir = Path(tempfile.mkdtemp(prefix="start_nodes.", dir=args.directory))
        extractor_config = pool_dir / "graphs.csv"
        write_csv(extractor_config, rows)
        command(
            args.directory / "prepare.log",
            [BUILD / "pairs_extractor", "-c", extractor_config, "-o", pool_dir, "--start-only"],
        )
    else:
        pool_dir = args.reuse_candidates
    pools = []
    for row, name in zip(rows, names, strict=True):
        path = pool_dir / name
        print(f"{row[0]}: {pool_size(path)} eligible sources", flush=True)
        pools.append([*row, str(path)])
    write_csv(output, pools)
    print(output)


def point_seed(seed, row, mode, size):
    data = json.dumps([seed, *row[:2], mode, size]).encode()
    return int.from_bytes(hashlib.blake2b(data, digest_size=8).digest(), "big")


def read_baseline(path):
    with path.open(newline="") as stream:
        rows = list(csv.DictReader(stream))
    if len(rows) != CFL_BASELINE_ROUNDS:
        raise ValueError(f"{path}: expected {CFL_BASELINE_ROUNDS} CFL baseline measurements, got {len(rows)}")
    times = []
    for i, row in enumerate(rows, start=1):
        try:
            elapsed = int(row["cfl_ns"])
            if int(row["round"]) != i or elapsed < 0:
                raise ValueError("wrong round or negative measurement")
        except (KeyError, TypeError, ValueError) as error:
            raise ValueError(f"{path}: invalid baseline row {i}: {error}") from error
        times.append(elapsed)
    times.sort()
    middle = len(times) // 2
    return times[middle - 1] + times[middle]


def count_outcomes(path, size, *, baseline_twice_ns=None, stop_at_wins=ALL_PAIRS_FUTILITY_WINS):
    all_pairs = baseline_twice_ns is not None
    stop_at_losses = QUERIES - stop_at_wins + 1
    wins = 0
    losses = 0
    with path.open(newline="") as stream:
        for count, row in enumerate(csv.DictReader(stream), start=1):
            if count > QUERIES or (all_pairs and (wins == stop_at_wins or losses == stop_at_losses)):
                raise ValueError(f"{path}: unexpected query after the stopping point")
            try:
                if int(row["query"]) != count or len(row["sources"].split()) != size:
                    raise ValueError("wrong query ID or source count")
                cfl = int(row["cfl_median_twice_ns"] if all_pairs else row["cfl_ns_1"])
                rsm = int(row["rsm_ns_1"])
                if min(cfl, rsm) < 0:
                    raise ValueError("negative measurement")
                if all_pairs and cfl != baseline_twice_ns:
                    raise ValueError("CFL median differs from the graph baseline")
            except (KeyError, TypeError, ValueError, AttributeError) as error:
                raise ValueError(f"{path}: invalid row for query {count}: {error}") from error
            if (2 * rsm if all_pairs else rsm) < cfl:
                wins += 1
            else:
                losses += 1
    if all_pairs:
        if wins != stop_at_wins and losses != stop_at_losses:
            raise ValueError(f"{path}: expected {stop_at_losses} losses or {stop_at_wins} wins")
    elif wins + losses != QUERIES:
        raise ValueError(f"{path}: expected {QUERIES} paired queries, got {wins + losses}")
    return wins, losses


def find_upper(size_of_pool, measure, *, start=SOURCE_SIZE_STEP):
    for size in range(start, size_of_pool + 1, SOURCE_SIZE_STEP):
        if measure(size):
            return "confirmed", size
    return "no_confirmed_upper", None


def find_upper_geometric(size_of_pool, measure):
    size = LINEAR_START_SIZE
    while size <= size_of_pool:
        if measure(size):
            return "confirmed", size
        size *= LINEAR_SIZE_MULTIPLIER
    return "no_confirmed_upper", None


def find_upper_percent(size_of_pool, measure):
    if not size_of_pool:
        return "no_confirmed_upper", None, None

    # The indices outside the grid stand for untested 0% and no boundary through 100%.
    last = 100 // SOURCE_PERCENT_STEP
    lower, upper = 0, last + 1
    while upper - lower > 1:
        middle = (lower + upper) // 2
        percent = middle * SOURCE_PERCENT_STEP
        size = max(1, size_of_pool * percent // 100)
        if measure(size, percent=percent):
            upper = middle
        else:
            lower = middle
    if upper > last:
        return "no_confirmed_upper", None, None
    percent = upper * SOURCE_PERCENT_STEP
    return "confirmed", max(1, size_of_pool * percent // 100), percent


def vs_all_pairs(args, *, mode="vs-all-pairs"):
    allowed_grammars = LINEAR_GRAMMARS if mode == LINEAR_MODE else None
    pools = args.directory / "pools.csv"
    if not pools.exists():
        if args.config is None and args.grammar is None:
            raise ValueError(f"{pools} is missing. Use --grammar or --config to prepare eligible sources")
        prepare(args, allowed_grammars=allowed_grammars)
    elif args.config is not None:
        raise ValueError(f"{pools} already exists. Omit --config to reuse these pools or choose another directory")
    paired(args, mode=mode)


def paired(args, *, mode="paired"):
    csv.field_size_limit(sys.maxsize)
    all_pairs = mode != "paired"
    linear = mode == LINEAR_MODE
    percent_search = all_pairs and not linear
    stop_at_wins = LINEAR_WINS if linear else ALL_PAIRS_FUTILITY_WINS
    config = args.directory / "pools.csv"
    grammar = args.grammar if all_pairs else None
    allowed_grammars = LINEAR_GRAMMARS if linear else None
    rows = select_grammar(read_config(config, 4), grammar, config, allowed_grammars=allowed_grammars)
    pools = [(row, pool_size(ROOT / row[3])) for row in rows]
    stage = Path(tempfile.mkdtemp(prefix=f"{mode}.", dir=args.directory))
    print(f"Run directory: {stage}", flush=True)
    settings = {
        "mode": mode,
        "seed": args.seed,
        "pools": str(config),
        "max_queries_per_point": QUERIES,
    }
    if all_pairs:
        settings.update(
            grammar=grammar,
            stop_at_wins=stop_at_wins,
            stop_at_losses=QUERIES - stop_at_wins + 1,
            cfl_baseline_rounds=CFL_BASELINE_ROUNDS,
        )
    if percent_search:
        settings.update(
            min_losses=ALL_PAIRS_LOSSES,
            starting_source_percent=50,
            source_percent_step=SOURCE_PERCENT_STEP,
        )
    elif linear:
        settings.update(
            min_wins=LINEAR_WINS,
            starting_source_size=LINEAR_START_SIZE,
            source_size_multiplier=LINEAR_SIZE_MULTIPLIER,
        )
    else:
        settings.update(
            min_wins=MULTISOURCE_WINS, starting_source_size=SOURCE_SIZE_STEP, source_size_step=SOURCE_SIZE_STEP
        )
    (stage / "settings.json").write_text(json.dumps(settings, indent=2) + "\n")

    with (
        (stage / "points.csv").open("x", newline="") as points,
        (stage / "intervals.csv").open("x", newline="") as intervals,
    ):
        points_writer = csv.writer(points)
        intervals_writer = csv.writer(intervals)
        points_writer.writerow(
            ("graph", "cnf", "source_size", "queries", "seed", "rsm_wins", "rsm_losses", "status", "raw_csv")
            + (("source_percent",) if percent_search else ())
            + (("eligible_count", "cfl_median_twice_ns") if all_pairs else ())
        )
        intervals_writer.writerow(
            ("graph", "cnf", "status", "upper")
            + (("upper_percent",) if percent_search else ())
            + (("eligible_count",) if all_pairs else ())
        )
        points.flush()
        intervals.flush()

        def measure(row, graph_dir, size, *, percent=None, eligible_count=None, baseline_twice_ns=None):
            seed = point_seed(args.seed, row, mode, size)
            raw = graph_dir / f"point-{size}.csv"
            argv = [
                BUILD / "cfg_bench",
                "-c",
                graph_dir / "graph.csv",
                "--experiment",
                "--source-size",
                size,
                "--chunks",
                QUERIES,
                "--seed",
                seed,
                "--results-file",
                raw,
            ]
            if all_pairs:
                argv.extend(("--all-pairs", "--cfl-median-twice-ns", baseline_twice_ns))
                if linear:
                    argv.extend(("--stop-at-wins", stop_at_wins))
                elif Path(row[1]).stem == GRAMMARS["java_points_to"]:
                    argv.append("-b")
            # Several percentages can round to the same source count on a small pool.
            if not raw.exists():
                command(stage / "run.log", argv)
            wins, losses = count_outcomes(raw, size, baseline_twice_ns=baseline_twice_ns, stop_at_wins=stop_at_wins)
            if linear:
                boundary = wins < stop_at_wins
                status = "passed" if boundary else "continue"
            else:
                boundary = losses >= ALL_PAIRS_LOSSES if all_pairs else wins >= MULTISOURCE_WINS
                status = "passed" if boundary else "unresolved"
            queries = wins + losses
            point = (*row[:2], size, queries, seed, wins, losses, status, raw.relative_to(stage))
            points_writer.writerow(
                point
                + ((percent,) if percent_search else ())
                + ((eligible_count, baseline_twice_ns) if all_pairs else ())
            )
            points.flush()
            label = f"s={size}" if percent is None else f"{percent}% (s={size}/{eligible_count})"
            print(f"{row[0]} {label}: {wins}/{queries} RSM wins ({status})", flush=True)
            return boundary

        for i, (row, size) in enumerate(pools, start=1):
            graph_dir = stage / f"{i:02d}-{Path(row[0]).stem}"
            graph_dir.mkdir()
            graph_config = graph_dir / "graph.csv"
            write_csv(graph_config, [row])
            if linear and size < LINEAR_START_SIZE:
                intervals_writer.writerow((*row[:2], "insufficient_sources", None, size))
                print(f"{row[0]} has only {size} eligible sources; need {LINEAR_START_SIZE}", flush=True)
            elif all_pairs:
                baseline_twice_ns = None
                if size:
                    baseline = graph_dir / "cfl-baseline.csv"
                    command(
                        stage / "run.log",
                        [
                            BUILD / "cfg_bench",
                            "-c",
                            graph_config,
                            "--experiment",
                            "--all-pairs-baseline",
                            "--results-file",
                            baseline,
                        ],
                    )
                    baseline_twice_ns = read_baseline(baseline)
                    median_ns = f"{baseline_twice_ns // 2}{'.5' if baseline_twice_ns % 2 else ''}"
                    print(f"{row[0]} CFL_adv baseline median: {median_ns} ns", flush=True)
                measure_point = partial(
                    measure, row, graph_dir, eligible_count=size, baseline_twice_ns=baseline_twice_ns
                )
                if linear:
                    status, upper = find_upper_geometric(size, measure_point)
                    intervals_writer.writerow((*row[:2], status, upper, size))
                else:
                    status, upper, percent = find_upper_percent(size, measure_point)
                    intervals_writer.writerow((*row[:2], status, upper, percent, size))
            else:
                status, upper = find_upper(size, partial(measure, row, graph_dir))
                intervals_writer.writerow((*row[:2], status, upper))
            intervals.flush()
    print(f"Upper bounds: {stage / 'intervals.csv'}")


def master_seed(text):
    value = int(text)
    if not 0 <= value < 2**64:
        raise argparse.ArgumentTypeError("seed must be an unsigned 64-bit integer")
    return value


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="phase", required=True)
    for name, action in (
        ("prepare", prepare),
        ("paired", paired),
        ("vs-all-pairs", vs_all_pairs),
        (LINEAR_MODE, partial(vs_all_pairs, mode=LINEAR_MODE)),
    ):
        subparser = commands.add_parser(name)
        subparser.set_defaults(action=action)
        subparser.add_argument("directory", type=lambda value: Path(value).resolve(), help="campaign directory")
    for name in ("prepare", "vs-all-pairs", LINEAR_MODE):
        commands.choices[name].add_argument("--config", type=lambda value: Path(value).resolve())
        commands.choices[name].add_argument("--grammar", choices=LINEAR_GRAMMARS if name == LINEAR_MODE else GRAMMARS)
    commands.choices["prepare"].add_argument("--reuse-candidates", type=lambda value: Path(value).resolve())
    for name in ("vs-all-pairs", LINEAR_MODE):
        commands.choices[name].set_defaults(reuse_candidates=None)
    for name in ("paired", "vs-all-pairs", LINEAR_MODE):
        commands.choices[name].add_argument("--seed", type=master_seed, default=2026)
    args = parser.parse_args()
    try:
        args.action(args)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"{args.phase}: {error}\nLogs are in the campaign directory and its run subdirectories.\n")


if __name__ == "__main__":
    main()
