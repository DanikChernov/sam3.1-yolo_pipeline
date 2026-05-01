#!/usr/bin/env python3
import csv
import os
import sys
import tempfile

REPLACEMENT_STR = "anonymized"


def main():
    if len(sys.argv) != 3:
        print(
            "Usage: anonymize_attributes.py <file.csv> <col1[,col2,...]>",
            file=sys.stderr,
        )
        sys.exit(1)

    path, columns_arg = sys.argv[1], sys.argv[2]
    anonymize_attr = {c.strip() for c in columns_arg.split(",") if c.strip()}

    dir_name = os.path.dirname(os.path.abspath(path))
    fd, tmp_path = tempfile.mkstemp(prefix=".anonymize_", dir=dir_name)
    try:
        with open(path, newline="") as fin, os.fdopen(fd, "w", newline="") as fout:
            reader = csv.DictReader(fin)
            fieldnames = reader.fieldnames or []
            missing = anonymize_attr - set(fieldnames)
            if missing:
                print(
                    f"Warning: column(s) not found in CSV: {', '.join(sorted(missing))}",
                    file=sys.stderr,
                )
                anonymize_attr -= missing

            writer = csv.DictWriter(fout, fieldnames=fieldnames)
            writer.writeheader()
            for row in reader:
                for col in anonymize_attr:
                    if row[col] != "":
                        row[col] = REPLACEMENT_STR
                writer.writerow(row)
        os.replace(tmp_path, path)
    except Exception:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)
        raise


if __name__ == "__main__":
    main()
