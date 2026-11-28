"""Plot paired CFG_bench timings as speedup and absolute-time violins.

Pass one --cell GROUP GRAPH SOURCES CSV per distribution. Each graph gets its
own panel. GROUP identifies a series across panels. List the lower size
group first (blue) and the upper size group second (orange). Each CSV may
supply multiple cells. Each completed query contributes two medians of its
timed rounds. Requires Matplotlib and NumPy.
"""

import argparse
import csv
import sys
from collections import defaultdict
from dataclasses import dataclass
from itertools import cycle
from pathlib import Path
from statistics import median

import matplotlib
import numpy as np

matplotlib.use("Agg")
from matplotlib import pyplot as plt
from matplotlib.colors import to_rgba
from matplotlib.patches import Patch
from matplotlib.ticker import FixedLocator, FuncFormatter, MaxNLocator


@dataclass(frozen=True)
class Cell:
    group: str
    graph: str
    sources: int
    path: Path


REQUIRED_FIELDS = {
    "graph",
    "cnf",
    "source_size",
    "query",
    "round",
    "rounds",
    "verification",
    "sources",
    "rsm_ns",
    "rsm_status",
    "rsm_count",
    "rsm_hash",
    "cfl_ns",
    "cfl_status",
    "cfl_count",
    "cfl_hash",
}
ALGORITHMS = ("CFPQ-RSM", "CFL-multsrc-adv")


def paired_medians(rows, label):
    identities = {
        (row["graph"], row["cnf"], row.get("seed"), row.get("plan_id"))
        for row in rows
        if all(row[key] is not None for key in REQUIRED_FIELDS)
    }
    if len(identities) > 1:
        raise ValueError(f"{label}: selection matches more than one graph, grammar or run")

    by_query = defaultdict(list)
    for row in rows:
        by_query[int(row["query"])].append(row)

    pairs = []
    incomplete = 0
    for query, repeats in by_query.items():
        complete_rows = [r for r in repeats if all(r[key] is not None for key in REQUIRED_FIELDS)]
        for row in complete_rows:
            if (
                row["verification"] not in {"hash", "exact"}
                or row["rsm_status"] != "0"
                or row["cfl_status"] != "0"
                or row["rsm_count"] != row["cfl_count"]
                or row["rsm_hash"] != row["cfl_hash"]
            ):
                raise ValueError(f"{label}: query {query}, round {row['round']} failed verification")
        if len(complete_rows) < len(repeats):
            incomplete += 1
            continue

        round_count = int(repeats[0]["rounds"])
        rounds = {int(row["round"]): row for row in repeats}
        if (
            round_count < 1
            or len(rounds) != len(repeats)
            or not all(0 <= i <= round_count for i in rounds)
            or any(row["rounds"] != repeats[0]["rounds"] or row["sources"] != repeats[0]["sources"] for row in repeats)
        ):
            raise ValueError(f"{label}: inconsistent rounds or source sets for query {query}")
        if len(rounds) != round_count + 1:
            incomplete += 1
            continue

        measured = [row for i, row in rounds.items() if i != 0]
        rsm = [int(row["rsm_ns"]) for row in measured]
        cfl = [int(row["cfl_ns"]) for row in measured]
        if min(rsm + cfl) <= 0:
            raise ValueError(f"{label}: nonpositive time in query {query}")
        pairs.append((median(rsm), median(cfl)))

    if incomplete:
        print(f"{label}: skipped {incomplete} incomplete queries", file=sys.stderr)
    if not pairs:
        raise ValueError(f"{label}: no complete paired queries")
    return np.asarray(pairs)


def load_samples(cells):
    by_path = defaultdict(dict)
    for cell in cells:
        by_path[cell.path].setdefault((cell.graph, cell.sources), [])

    csv.field_size_limit(sys.maxsize)
    samples = {}
    for path, selected in by_path.items():
        with path.open(encoding="utf-8", newline="") as file:
            reader = csv.DictReader(file)
            missing = REQUIRED_FIELDS - set(reader.fieldnames or [])
            if missing:
                raise ValueError(f"{path}: missing paired timings columns {', '.join(sorted(missing))}")
            for row in reader:
                if not row["graph"] or row["source_size"] is None or row["query"] is None:
                    print(f"{path}: skipped incomplete CSV row {reader.line_num}", file=sys.stderr)
                    continue
                size = int(row["source_size"])
                for graph in {row["graph"], Path(row["graph"]).stem}:
                    key = graph, size
                    if key in selected:
                        selected[key].append(row)
        for (graph, size), rows in selected.items():
            samples[path, graph, size] = paired_medians(rows, f"{path} ({graph}, s={size})")
    return {cell: samples[cell.path, cell.graph, cell.sources] for cell in cells}


def draw_violin(ax, position, values, transform, color):
    transformed = transform(values)
    if np.ptp(transformed) > 0:
        body = ax.violinplot(transformed, positions=[position], widths=0.78, showextrema=False, points=160)["bodies"][0]
        body.set(facecolor=to_rgba(color, 0.26), edgecolor=color, linewidth=1.15)

    q1, mid, q3 = transform(np.quantile(values, [0.25, 0.50, 0.75]))
    ax.vlines(position, q1, q3, color=color, linewidth=3.5, zorder=3)
    ax.hlines(mid, position - 0.14, position + 0.14, color="#1f2937", linewidth=2, zorder=4)


def set_log_ticks(ax, base):
    lower, upper = ax.get_ylim()
    exponents = np.arange(np.floor(lower), np.ceil(upper) + 1)
    subdivisions = np.log10([1, 2, 5]) if base == 10 else [0]
    ticks = np.add.outer(exponents, subdivisions).ravel()
    visible = ticks[(ticks >= lower) & (ticks <= upper)]
    if 3 <= len(visible) <= 11:
        ax.yaxis.set_major_locator(FixedLocator(visible))
    else:
        ax.yaxis.set_major_locator(MaxNLocator(nbins=7, integer=base == 2 or upper - lower >= 5))
    ax.yaxis.set_major_formatter(FuncFormatter(lambda y, _: f"{base**y:.3g}" + ("×" if base == 2 else "")))


def draw_panel(ax, cells, samples, colors, *, relative):
    transform = np.log2 if relative else np.log10
    ax.set_axisbelow(True)
    ax.grid(axis="y", color="#e4e8ed", linewidth=0.8)
    ax.spines[["top", "right"]].set_visible(False)
    ax.spines[["bottom", "left"]].set_color("#b0b9c3")
    if relative:
        ax.axhline(0, color="#4b5563", linewidth=1.1, linestyle="--", zorder=1)

    positions = []
    tick_labels = []
    for index, algorithm in enumerate((None,) if relative else ALGORITHMS):
        block = np.arange(len(cells)) + index * (len(cells) + 0.7)
        if positions:
            ax.axvline((positions[-1] + block[0]) / 2, color="#e4e8ed", linewidth=0.8, zorder=0)
        for x, cell in zip(block, cells, strict=True):
            rsm, cfl = samples[cell].T
            values = cfl / rsm if relative else samples[cell][:, index] * 1e-9
            draw_violin(ax, x, values, transform, colors[cell.group])
            label = f"s={cell.sources}"
            if relative:
                label = f"{cell.sources} sources\n{np.count_nonzero(rsm <= cfl)}/{len(rsm)} wins"
            tick_labels.append(label)
        positions.extend(block)
        if algorithm is not None:
            ax.text(
                block.mean(),
                -0.10,
                algorithm,
                transform=ax.get_xaxis_transform(),
                ha="center",
                va="top",
                color="#374151",
                fontsize=10,
            )
    ax.set_xticks(positions, tick_labels)
    ax.set_xlim(-0.6, positions[-1] + 0.6)
    ax.tick_params(axis="x", length=0, pad=6)


def draw_chart(samples, *, relative, columns=None):
    groups = list(dict.fromkeys(cell.group for cell in samples))
    colors = dict(zip(groups, cycle(plt.get_cmap("tab10").colors)))
    graphs = defaultdict(dict)
    for cell in samples:
        graphs[cell.graph][cell.group] = cell

    multiplier = 1 if relative else 2
    widths = [max(2.8, 1.1 * len(cells) * multiplier) for cells in graphs.values()]
    columns = min(columns or len(graphs), len(graphs))
    rows = (len(graphs) + columns - 1) // columns
    column_widths = [max(widths[column::columns]) for column in range(columns)]
    legend_rows = (len(groups) + 4) // 5
    single_row_height = 4.9 + 0.25 * (legend_rows - 1)
    height = single_row_height + 4.0 * (rows - 1)
    margin_scale = single_row_height / height
    fig, grid = plt.subplots(
        rows,
        columns,
        squeeze=False,
        sharey=True,
        width_ratios=column_widths,
        figsize=(max(5.5, 1.4 + sum(column_widths)), height),
    )
    fig.subplots_adjust(
        left=0.12,
        right=0.98,
        top=1 - (0.22 + 0.05 * (legend_rows - 1)) * margin_scale,
        bottom=0.17 * margin_scale,
        wspace=0.22,
        hspace=0.46,
    )
    axes = grid.ravel()
    title = "Relative speedup" if relative else "Absolute query time"
    fig.suptitle(
        title, x=0.12, y=1 - 0.03 * margin_scale, ha="left", fontsize=17, fontweight="bold", color="#1f2937",
    )
    fig.legend(
        handles=[Patch(facecolor=colors[group], label=group) for group in groups],
        loc="upper left",
        bbox_to_anchor=(0.113, 1 - 0.095 * margin_scale),
        ncol=min(len(groups), 5),
        frameon=False,
    )
    ylabel = "RSM speedup (CFL / RSM)" if relative else "Median time per query (s)"
    for index, (graph, choices) in enumerate(graphs.items()):
        ax = axes[index]
        name = Path(graph).stem
        ax.set_title(name[:1].upper() + name[1:], fontweight="bold", loc="left", pad=9)
        draw_panel(ax, [choices[group] for group in groups if group in choices], samples, colors, relative=relative)
        if index % columns == 0:
            ax.set_ylabel(ylabel)
    for ax in axes[len(graphs):]:
        ax.set_visible(False)

    set_log_ticks(axes[0], 2 if relative else 10)
    return fig


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--cell",
        nargs=4,
        action="append",
        required=True,
        metavar=("GROUP", "GRAPH", "SOURCES", "CSV"),
        help="one graph and source count from a paired timings CSV; repeat for each cell",
    )
    parser.add_argument("-o", "--output-dir", type=Path, required=True)
    parser.add_argument("--format", choices=("png", "pdf", "svg"), default="png")
    parser.add_argument("--columns", type=int, help="maximum number of graph panels per row")
    args = parser.parse_args()

    try:
        if args.columns is not None and args.columns < 1:
            raise ValueError("--columns must be positive")
        cells = [
            Cell(group, graph, int(sources), Path(csv_path).resolve()) for group, graph, sources, csv_path in args.cell
        ]
        if any(not cell.group or not cell.graph or cell.sources < 1 for cell in cells):
            raise ValueError("each cell needs a group, graph and positive source count")
        if len({(cell.group, cell.graph) for cell in cells}) != len(cells):
            raise ValueError("each group can contain only one source count per graph")
        samples = load_samples(cells)
        args.output_dir.mkdir(parents=True, exist_ok=True)
        for relative, basename in ((True, "relative_speedup"), (False, "absolute_time")):
            fig = draw_chart(samples, relative=relative, columns=args.columns)
            path = args.output_dir / f"{basename}.{args.format}"
            fig.savefig(path, dpi=220, bbox_inches="tight")
            plt.close(fig)
            print(path)
    except (OSError, ValueError, csv.Error) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
