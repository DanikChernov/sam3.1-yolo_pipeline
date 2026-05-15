from __future__ import annotations

import argparse
import sys
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from huggingface_hub import get_token


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Download a SAM3 checkpoint from Hugging Face with resume support.")
    parser.add_argument("--repo-id", default="facebook/sam3", help="Hugging Face model repo id.")
    parser.add_argument("--filename", default="sam3.pt", help="Checkpoint filename inside the repo.")
    parser.add_argument("--output", required=True, help="Local destination path for the checkpoint.")
    parser.add_argument("--chunk-size-mb", type=int, default=8, help="Chunk size in MiB for streaming.")
    return parser


def _build_request(url: str, token: str, range_header: str | None = None, method: str = "GET") -> Request:
    headers = {"Authorization": f"Bearer {token}"}
    if range_header:
        headers["Range"] = range_header
    return Request(url, headers=headers, method=method)


def _resolve_download_url(repo_id: str, filename: str, token: str) -> tuple[str, int]:
    url = f"https://huggingface.co/{repo_id}/resolve/main/{filename}"
    with urlopen(_build_request(url, token, method="HEAD"), timeout=60) as response:
        resolved_url = response.geturl()
        content_length = int(response.headers.get("Content-Length", "0"))
    return resolved_url, content_length


def download_checkpoint(repo_id: str, filename: str, output_path: Path, chunk_size_mb: int) -> None:
    token = get_token()
    if not token:
        raise RuntimeError("No Hugging Face token found. Run `hf auth login` first.")

    download_url, total_bytes = _resolve_download_url(repo_id, filename, token)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    partial_bytes = output_path.stat().st_size if output_path.exists() else 0
    if total_bytes and partial_bytes >= total_bytes:
        print(f"Checkpoint already present: {output_path} ({partial_bytes} bytes)")
        return

    range_header = f"bytes={partial_bytes}-" if partial_bytes else None
    chunk_size = max(1, chunk_size_mb) * 1024 * 1024
    mode = "ab" if partial_bytes else "wb"

    try:
        with urlopen(_build_request(download_url, token, range_header), timeout=60) as response:
            with output_path.open(mode) as handle:
                downloaded = partial_bytes
                while True:
                    chunk = response.read(chunk_size)
                    if not chunk:
                        break
                    handle.write(chunk)
                    downloaded += len(chunk)
                    if total_bytes:
                        percent = (downloaded / total_bytes) * 100.0
                        print(f"{downloaded}/{total_bytes} bytes ({percent:.2f}%)", flush=True)
                    else:
                        print(f"{downloaded} bytes", flush=True)
    except HTTPError as exc:
        if exc.code == 416 and output_path.exists():
            print(f"Checkpoint already complete: {output_path}")
            return
        raise


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    output_path = Path(args.output).resolve()
    download_checkpoint(args.repo_id, args.filename, output_path, args.chunk_size_mb)
    print(output_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
