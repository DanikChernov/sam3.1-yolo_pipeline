#!/usr/bin/env python3
"""
Plot a histogram from a CSV file containing a single column of values.

Usage:
    python plot_histogram.py <csv_file> [--column COLUMN] [--bins BINS] [--title TITLE] [--xlabel XLABEL]
"""

import argparse
import sys
import numpy as np
import pandas as pd
import matplotlib.pyplot as plt


def main():
    parser = argparse.ArgumentParser(description="Plot a histogram from a single-column CSV file.")
    parser.add_argument("csv_file", help="Path to the CSV file")
    parser.add_argument("--column", default=None, help="Column name to plot (default: first column)")
    parser.add_argument("--bins", type=int, default=30, help="Number of histogram bins (default: 30)")
    parser.add_argument("--title", default=None, help="Plot title")
    parser.add_argument("--xlabel", default=None, help="X-axis label")
    parser.add_argument("--output", default=None, help="Save plot to file instead of displaying it")
    args = parser.parse_args()

    try:
        df = pd.read_csv(args.csv_file)
    except FileNotFoundError:
        print(f"Error: file not found: {args.csv_file}", file=sys.stderr)
        sys.exit(1)
    except Exception as e:
        print(f"Error reading CSV: {e}", file=sys.stderr)
        sys.exit(1)

    column = args.column if args.column else df.columns[0]
    if column not in df.columns:
        print(f"Error: column '{column}' not found. Available columns: {list(df.columns)}", file=sys.stderr)
        sys.exit(1)

    values = pd.to_numeric(df[column], errors="coerce").dropna()
    if values.empty:
        print(f"Error: no numeric values found in column '{column}'", file=sys.stderr)
        sys.exit(1)

    title = args.title or f"Histogram of {column}"
    xlabel = args.xlabel or column

    fig, ax = plt.subplots(figsize=(10, 6))
    ax.hist(values, bins=args.bins, edgecolor="black", alpha=0.7, weights=[100 / len(values)] * len(values))
    ax.set_title(title)
    ax.set_xlabel(xlabel)
    ax.set_ylabel("Percentage (%)")
    ax.yaxis.set_major_formatter(plt.FuncFormatter(lambda y, _: f"{y:.1f}%"))

    stats = f"n={len(values)}  mean={values.mean():.3g}  std={values.std():.3g}  min={values.min():.3g}  max={values.max():.3g}"
    ax.set_xlabel(f"{xlabel}\n{stats}", fontsize=10)

    ax.xaxis.set_major_locator(plt.MultipleLocator(300))
    ax.minorticks_on()
    ax.grid(which="major", linestyle="-", linewidth=0.8, alpha=0.7)
    ax.grid(which="minor", linestyle="--", linewidth=0.16, alpha=0.7)

    DAY = 1440
    max_days = int(values.max() // DAY) + 1
    print(f"{'Threshold':<20} {'% of records':>12}")
    print("-" * 33)
    for day in range(1, max_days + 1):
        threshold = day * DAY
        pct = (values < threshold).sum() / len(values) * 100
        print(f"< {day}d ({threshold} min):{pct:>10.2f}%")

    plt.tight_layout()

    if args.output:
        plt.savefig(args.output, dpi=150)
        print(f"Plot saved to {args.output}")
    else:
        plt.show()


if __name__ == "__main__":
    main()
